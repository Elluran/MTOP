from __future__ import annotations

import asyncio
import html
import logging
import threading
from functools import wraps

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestUsers,
    MenuButtonCommands,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from mtop.config import CREDS_MISSING_MSG, config as cfg
from mtop.tg import service as svc
from mtop.ui.job_list import format_created_dt, priority_symbol, seconds_to_dhm

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mtop.tg")

dp = Dispatcher()
_jobs: dict[int, list[dict]] = {}
_msgs: dict[int, list[int]] = {}
# admin_chat_id -> "allow" | "deny" while waiting for picker/contact
_admin_pick: dict[int, str] = {}
REQ_ALLOW = 1
REQ_DENY = 2
WORKSPACES = ["DGX2-MT", "A100-MT", "SR003", "SR004", "SR005", "SR006", "SR008"]


def remember(chat_id: int, msg: Message | None) -> None:
    if msg is None:
        return
    ids = _msgs.setdefault(chat_id, [])
    if msg.message_id not in ids:
        ids.append(msg.message_id)
    if len(ids) > 300:
        _msgs[chat_id] = ids[-300:]


def allowed(uid: int) -> bool:
    return not cfg.telegram_allow or uid in cfg.telegram_allow


def is_admin(uid: int) -> bool:
    return cfg.is_telegram_admin(uid)


def guard(fn):
    @wraps(fn)
    async def wrapper(event, *args, **kwargs):
        user = event.from_user
        if not user or not allowed(user.id):
            text = f"access denied ({getattr(user, 'id', '?')})"
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            else:
                await event.answer(text)
            return
        return await fn(event, *args, **kwargs)

    return wrapper


def admin_guard(fn):
    @wraps(fn)
    async def wrapper(event, *args, **kwargs):
        user = event.from_user
        if not user or not allowed(user.id):
            text = f"access denied ({getattr(user, 'id', '?')})"
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            else:
                await event.answer(text)
            return
        if not is_admin(user.id):
            text = "admin only"
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            else:
                await event.answer(text)
            return
        return await fn(event, *args, **kwargs)

    return wrapper


def pick_user_kb(request_id: int) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="Выбрать из контактов",
                    request_users=KeyboardButtonRequestUsers(
                        request_id=request_id,
                        user_is_bot=False,
                        max_quantity=1,
                        request_name=True,
                        request_username=True,
                    ),
                )
            ],
            [KeyboardButton(text="Отмена")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def _parse_user_id(message: Message, args: str | None) -> int | None:
    raw = (args or "").strip()
    if raw.startswith("@"):
        return None  # resolve async via get_chat
    if raw:
        try:
            return int(raw.split()[0])
        except ValueError:
            return None
    reply = message.reply_to_message
    if reply and reply.contact and reply.contact.user_id:
        return reply.contact.user_id
    if reply and reply.from_user and not reply.from_user.is_bot:
        return reply.from_user.id
    if reply and getattr(reply, "forward_from", None):
        return reply.forward_from.id
    if getattr(message, "forward_from", None):
        return message.forward_from.id
    if message.contact and message.contact.user_id:
        return message.contact.user_id
    return None


async def _resolve_uid(message: Message, args: str | None) -> tuple[int | None, str]:
    """Return (user_id, label). label is for display."""
    raw = (args or "").strip()
    if raw.startswith("@"):
        try:
            chat = await message.bot.get_chat(raw)
        except Exception:
            return None, raw
        label = f"@{chat.username}" if chat.username else str(chat.id)
        return chat.id, label
    uid = _parse_user_id(message, args)
    if uid is None:
        return None, raw
    return uid, str(uid)


def _format_chat_label(chat) -> str:
    if getattr(chat, "username", None):
        return f"@{chat.username}"
    name = " ".join(
        p for p in (getattr(chat, "first_name", None), getattr(chat, "last_name", None)) if p
    )
    return name or str(chat.id)


async def _resolve_label(bot: Bot, uid: int, hint: str | None = None) -> str:
    """Best-effort display name: live chat → hint → saved → id."""
    try:
        chat = await bot.get_chat(uid)
        label = _format_chat_label(chat)
        await run(cfg.set_telegram_allow_name, uid, label)
        return label
    except Exception:
        pass
    if hint and hint.strip() and hint.strip() != str(uid):
        await run(cfg.set_telegram_allow_name, uid, hint.strip())
        return hint.strip()
    saved = cfg.telegram_allow_label(uid)
    return saved or str(uid)


async def _apply_allow(message: Message, uid: int, label: str | None = None) -> None:
    who = await _resolve_label(message.bot, uid, label)
    added = await run(cfg.add_telegram_allow, uid, who)
    text = f"added {esc(who)}" if added else f"already {esc(who)}"
    msg = await message.answer(text, parse_mode="HTML", reply_markup=ReplyKeyboardRemove())
    remember(message.chat.id, msg)


async def _apply_deny(message: Message, uid: int, label: str | None = None) -> None:
    who = await _resolve_label(message.bot, uid, label)
    try:
        removed = await run(cfg.remove_telegram_allow, uid)
    except ValueError as exc:
        msg = await message.answer(esc(exc), reply_markup=ReplyKeyboardRemove())
        remember(message.chat.id, msg)
        return
    text = f"removed {esc(who)}" if removed else f"not in list {esc(who)}"
    msg = await message.answer(text, parse_mode="HTML", reply_markup=ReplyKeyboardRemove())
    remember(message.chat.id, msg)


async def run(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


def _status(job: dict) -> str:
    return job.get("display_status") or job.get("status") or "?"


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=False)


def text_bar(used, total, width: int = 12) -> str:
    total = max(0, int(total or 0))
    used = min(max(0, int(used or 0)), total) if total else 0
    filled = int(width * used / total) if total else 0
    return "█" * filled + "░" * (width - filled)


def short_node(name: str) -> str:
    for suf in (".sr008", ".sr006", ".sr005", ".sr004", ".sr003", ".sr007"):
        if name.endswith(suf):
            return name[: -len(suf)]
    return name


def fmt_nodes(nodes: list[str]) -> str:
    if not nodes:
        return "—"
    return ", ".join(short_node(n) for n in nodes)


def home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Jobs", callback_data="m:jobs")],
            [
                InlineKeyboardButton(text="Nodes", callback_data="m:nodes"),
                InlineKeyboardButton(text="Jupyters", callback_data="m:jup"),
            ],
            [InlineKeyboardButton(text="Scope", callback_data="m:scope")],
        ]
    )


def job_actions_kb(idx: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Stop", callback_data=f"js:{idx}"),
                InlineKeyboardButton(text="Save logs", callback_data=f"jl:{idx}"),
            ]
        ]
    )


def section_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="start", callback_data="m:home")],
        ]
    )


def confirm_kb(idx: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Stop", callback_data=f"jsok:{idx}"),
                InlineKeyboardButton(text="Cancel", callback_data=f"jc:{idx}"),
            ]
        ]
    )


def nodes_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="all", callback_data="nf:all"),
                InlineKeyboardButton(text="free", callback_data="nf:free"),
                InlineKeyboardButton(text="partial", callback_data="nf:partial"),
                InlineKeyboardButton(text="full", callback_data="nf:full"),
            ],
            [InlineKeyboardButton(text="start", callback_data="m:home")],
        ]
    )


def scope_kb() -> InlineKeyboardMarkup:
    ws = [InlineKeyboardButton(text=w, callback_data=f"sw:{w}") for w in WORKSPACES]
    rows = [ws[i : i + 2] for i in range(0, len(ws), 2)]
    rows.append(
        [
            InlineKeyboardButton(text="Allocation", callback_data="sa"),
            InlineKeyboardButton(text="Queue", callback_data="sq"),
        ]
    )
    rows.append([InlineKeyboardButton(text="start", callback_data="m:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


HELP = (
    "<b>MTOP</b>\n"
    "/start — start\n"
    "/help — help\n"
    "/clear — удалить сообщения бота в чате\n\n"
    "Jobs / Nodes / Jupyters — кнопки на start.\n"
    "Stop / Save logs — под каждой job."
)

HELP_ADMIN = (
    "\n\n<b>Admin</b>\n"
    "/users — список доступа\n"
    "/allow — выбрать из контактов / контакт / @nick / id\n"
    "/deny — убрать так же"
)


async def _edit_or_answer(
    target,
    text: str,
    kb: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = "HTML",
):
    kwargs = {"reply_markup": kb} if kb is not None else {}
    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    if isinstance(target, CallbackQuery):
        chat_id = target.message.chat.id
        try:
            await target.message.edit_text(text, **kwargs)
            remember(chat_id, target.message)
        except Exception:
            msg = await target.message.answer(text, **kwargs)
            remember(chat_id, msg)
        await target.answer()
    else:
        msg = await target.answer(text, **kwargs)
        remember(target.chat.id, msg)


async def home_text() -> str:
    g = await run(svc.gpus_data)
    lines = ["<b>MTOP</b>", ""]
    alloc = esc(g.get("allocation_name") or "allocation")
    lines.append(alloc)
    if g.get("alloc_total") is not None:
        used, total = int(g["alloc_used"]), int(g["alloc_total"])
        lines.append(f"{text_bar(used, total)}  <b>{used}</b> / {total} GPUs Used")
    else:
        lines.append("… fetching gpus")
    q = g.get("queue")
    if q:
        lines += [
            "",
            f"{esc(q['name'])} (queue)",
            f"{text_bar(q['used'], q['total'])}  <b>{q['used']}</b> / {q['total']} GPUs Used",
            f"(jobs {q['jobs']}, jupyter {q['jupyter']}, shared {q['shared']})",
        ]
    return "\n".join(lines)


def job_card(job: dict, nodes_list: list[str] | None = None, idx: int | None = None) -> str:
    _ = idx
    st = _status(job)
    util = job.get("gpu_util")
    util_s = f"{util:.0f}%" if isinstance(util, (int, float)) else "—"
    p = priority_symbol(job.get("priority_class")) or "?"
    gpu = int(job.get("gpu_count") or 0)
    name = job.get("job_name") or "?"
    desc = (job.get("job_desc") or "").strip() or "—"
    queue = job.get("queue_name") or "?"
    inst = job.get("instance_type") or "?"
    if inst.count(".") >= 2:
        a, b, *rest = inst.split(".")
        inst = f"{a}.{b} {'.'.join(rest)}"
    age = seconds_to_dhm(job.get("duration") or "")
    created = format_created_dt(job.get("created_dt") or "")
    nodes = fmt_nodes(nodes_list or [])
    return "\n".join(
        [
            f"<b>{esc(name)}</b>",
            "",
            f"Status: {esc(st)}",
            f"Priority: {esc(p)}",
            f"GPUs: <b>{gpu}</b>",
            f"Utlz: {esc(util_s)}",
            "",
            esc(desc),
            "",
            f"Queue: {esc(queue)}",
            f"Created: {esc(created)}",
            f"Duration: {esc(age)}",
            f"Instance: {esc(inst)}",
            f"Nodes: {esc(nodes)}",
        ]
    )


def jupyter_card(row: dict) -> str:
    gpu = int(row.get("gpu") or 0)
    desc = (row.get("description") or "").strip() or "MISSING"
    node = short_node(row.get("node") or "—")
    return "\n".join(
        [
            f"<b>{esc(row.get('task') or '?')}</b>",
            "",
            f"Status: {esc(row.get('status') or 'running')}",
            f"GPUs: <b>{gpu}</b>",
            "",
            esc(desc),
            "",
            f"Queue: {esc(row.get('queue') or '—')}",
            f"Owner: {esc(row.get('user') or '—')}",
            f"Node: {esc(node)}",
        ]
    )


@dp.message(CommandStart())
@guard
async def cmd_start(message: Message):
    await _edit_or_answer(message, await home_text(), home_kb())


@dp.message(Command("help"))
@guard
async def cmd_help(message: Message):
    text = HELP
    if message.from_user and is_admin(message.from_user.id):
        text = HELP + HELP_ADMIN
    await _edit_or_answer(message, text, home_kb())


@dp.message(Command("users"))
@admin_guard
async def cmd_users(message: Message):
    users = cfg.list_telegram_allow()
    if not users:
        text = "allow list empty — все проходят"
    else:
        lines = ["<b>allow list</b>"]
        for uid in users:
            label = await _resolve_label(message.bot, uid)
            mark = " · admin" if is_admin(uid) else ""
            # show id only when we have no nick/name
            if label == str(uid):
                lines.append(f"<code>{uid}</code>{mark}")
            else:
                lines.append(f"{esc(label)}{mark}")
        text = "\n".join(lines)
    msg = await message.answer(text, parse_mode="HTML")
    remember(message.chat.id, msg)


@dp.message(Command("allow"))
@admin_guard
async def cmd_allow(message: Message, command: CommandObject):
    uid, label = await _resolve_uid(message, command.args)
    if uid is not None:
        _admin_pick.pop(message.chat.id, None)
        await _apply_allow(message, uid, label)
        return
    if (command.args or "").strip():
        msg = await message.answer(
            f"не нашёл пользователя: {esc((command.args or '').strip())}",
            parse_mode="HTML",
        )
        remember(message.chat.id, msg)
        return
    _admin_pick[message.chat.id] = "allow"
    msg = await message.answer(
        "Выбери пользователя из контактов или пришли контакт.\n"
        "Также можно: /allow @nick или /allow &lt;id&gt;",
        parse_mode="HTML",
        reply_markup=pick_user_kb(REQ_ALLOW),
    )
    remember(message.chat.id, msg)


@dp.message(Command("deny"))
@admin_guard
async def cmd_deny(message: Message, command: CommandObject):
    uid, label = await _resolve_uid(message, command.args)
    if uid is not None:
        _admin_pick.pop(message.chat.id, None)
        await _apply_deny(message, uid, label)
        return
    if (command.args or "").strip():
        msg = await message.answer(
            f"не нашёл пользователя: {esc((command.args or '').strip())}",
            parse_mode="HTML",
        )
        remember(message.chat.id, msg)
        return
    _admin_pick[message.chat.id] = "deny"
    msg = await message.answer(
        "Выбери пользователя для удаления из allow-листа.\n"
        "Или: /deny @nick / /deny &lt;id&gt;",
        parse_mode="HTML",
        reply_markup=pick_user_kb(REQ_DENY),
    )
    remember(message.chat.id, msg)


@dp.message(F.text == "Отмена")
@admin_guard
async def cmd_pick_cancel(message: Message):
    _admin_pick.pop(message.chat.id, None)
    msg = await message.answer("ok", reply_markup=ReplyKeyboardRemove())
    remember(message.chat.id, msg)


@dp.message(F.users_shared)
@admin_guard
async def on_users_shared(message: Message):
    shared = message.users_shared
    users = list(shared.users or [])
    uids = [u.user_id for u in users] if users else list(shared.user_ids or [])
    if not uids:
        msg = await message.answer("пусто", reply_markup=ReplyKeyboardRemove())
        remember(message.chat.id, msg)
        return
    uid = uids[0]
    label = str(uid)
    if users:
        u = users[0]
        parts = [p for p in (u.first_name, u.last_name) if p]
        nick = f"@{u.username}" if u.username else ""
        label = " ".join(parts + ([nick] if nick else [])) or str(uid)
    action = _admin_pick.pop(message.chat.id, None)
    if action is None:
        if shared.request_id == REQ_DENY:
            action = "deny"
        else:
            action = "allow"
    if action == "deny":
        await _apply_deny(message, uid, label)
    else:
        await _apply_allow(message, uid, label)


@dp.message(F.contact)
@admin_guard
async def on_contact(message: Message):
    if _admin_pick.get(message.chat.id) not in ("allow", "deny"):
        return
    contact = message.contact
    if not contact or not contact.user_id:
        msg = await message.answer(
            "в контакте нет telegram id (человек не в TG или скрыт)",
            reply_markup=ReplyKeyboardRemove(),
        )
        remember(message.chat.id, msg)
        _admin_pick.pop(message.chat.id, None)
        return
    uid = contact.user_id
    label = " ".join(
        p for p in (contact.first_name, contact.last_name, contact.phone_number) if p
    )
    action = _admin_pick.pop(message.chat.id, "allow")
    if action == "deny":
        await _apply_deny(message, uid, label)
    else:
        await _apply_allow(message, uid, label)


@dp.message(Command("clear"))
@guard
async def cmd_clear(message: Message):
    chat_id = message.chat.id
    ids = list(_msgs.pop(chat_id, []))
    ids.append(message.message_id)
    for mid in ids:
        try:
            await message.bot.delete_message(chat_id, mid)
        except Exception:
            pass
    note = await message.answer("cleared")
    await asyncio.sleep(1.5)
    try:
        await message.bot.delete_message(chat_id, note.message_id)
    except Exception:
        pass


@dp.message(Command("scope"))
@guard
async def cmd_scope(message: Message):
    msg = await message.answer(
        f"Scope\n{esc(svc.scope_line())}",
        parse_mode="HTML",
        reply_markup=scope_kb(),
    )
    remember(message.chat.id, msg)


@dp.message(Command("stop"))
@guard
async def cmd_stop(message: Message, command: CommandObject):
    name = (command.args or "").strip()
    if not name:
        msg = await message.answer("usage: /stop <name>")
        remember(message.chat.id, msg)
        return
    jobs = await run(svc.fetch_jobs)
    _jobs[message.chat.id] = jobs
    job = svc.find_job(jobs, name)
    if not job:
        msg = await message.answer("not found")
        remember(message.chat.id, msg)
        return
    idx = jobs.index(job)
    msg = await message.answer(
        f"STOP\n<code>{esc(job.get('job_name'))}</code>?",
        parse_mode="HTML",
        reply_markup=confirm_kb(idx),
    )
    remember(message.chat.id, msg)


@dp.callback_query(F.data.startswith("m:"))
@guard
async def on_menu(cq: CallbackQuery):
    key = cq.data.split(":", 1)[1]
    if key == "home":
        await _edit_or_answer(cq, await home_text(), home_kb())
    elif key == "help":
        await _edit_or_answer(cq, HELP, home_kb())
    elif key == "jobs":
        await show_jobs(cq)
    elif key == "nodes":
        await show_nodes(cq, "all")
    elif key == "jup":
        await show_jupyter(cq)
    elif key == "scope":
        await _edit_or_answer(cq, f"Scope\n{esc(svc.scope_line())}", scope_kb())
    else:
        await cq.answer()


@dp.callback_query(F.data.startswith("jl:"))
@guard
async def on_job_logs(cq: CallbackQuery):
    idx = int(cq.data.split(":")[1])
    job = job_at(cq.message.chat.id, idx)
    if not job:
        await cq.answer("устарело", show_alert=True)
        return
    await cq.answer("NFS logs…")
    try:
        filename, raw = await run(svc.logs_file, job["job_name"])
    except Exception as exc:
        await cq.message.answer(str(exc))
        return
    doc = await cq.message.answer_document(
        BufferedInputFile(raw, filename=filename),
        caption=job["job_name"],
    )
    remember(cq.message.chat.id, doc)


@dp.callback_query(F.data.regexp(r"^js:\d+$"))
@guard
async def on_job_stop_confirm(cq: CallbackQuery):
    idx = int(cq.data.split(":")[1])
    job = job_at(cq.message.chat.id, idx)
    if not job:
        await cq.answer("устарело", show_alert=True)
        return
    await cq.message.edit_text(
        f"STOP\n<code>{esc(job.get('job_name'))}</code>?",
        parse_mode="HTML",
        reply_markup=confirm_kb(idx),
    )
    await cq.answer()


@dp.callback_query(F.data.regexp(r"^jc:\d+$"))
@guard
async def on_job_cancel(cq: CallbackQuery):
    idx = int(cq.data.split(":")[1])
    job = job_at(cq.message.chat.id, idx)
    if not job:
        await cq.answer("устарело", show_alert=True)
        return
    nodes = await run(svc.job_nodes, job["job_name"])
    await cq.message.edit_text(
        job_card(job, nodes, idx),
        parse_mode="HTML",
        reply_markup=job_actions_kb(idx),
    )
    await cq.answer()


@dp.callback_query(F.data.regexp(r"^jsok:\d+$"))
@guard
async def on_job_stop(cq: CallbackQuery):
    idx = int(cq.data.split(":")[1])
    job = job_at(cq.message.chat.id, idx)
    if not job:
        await cq.answer("устарело", show_alert=True)
        return
    await cq.answer("…")
    text = await run(svc.stop_job, job["job_name"])
    await cq.message.edit_text(esc(text), parse_mode="HTML")


@dp.callback_query(F.data.startswith("nf:"))
@guard
async def on_nodes_filter(cq: CallbackQuery):
    await show_nodes(cq, cq.data.split(":")[1])


@dp.callback_query(F.data.startswith("sw:"))
@guard
async def on_scope_ws(cq: CallbackQuery):
    region = cq.data.split(":", 1)[1]
    await run(svc.set_scope, region)
    await _edit_or_answer(cq, f"Scope\n{svc.scope_line()}\nregion → {region}", scope_kb())


@dp.callback_query(F.data == "sa")
@guard
async def on_scope_alloc_list(cq: CallbackQuery):
    allocs = await run(svc.list_allocations)
    rows = [
        [
            InlineKeyboardButton(
                text=(a.get("name") or a["id"])[:40],
                callback_data=f"sa:{a['id']}",
            )
        ]
        for a in allocs[:20]
    ]
    rows.append([InlineKeyboardButton(text="« Scope", callback_data="m:scope")])
    await _edit_or_answer(cq, "Allocation:", InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("sa:"))
@guard
async def on_scope_alloc(cq: CallbackQuery):
    await run(svc.set_scope, None, cq.data.split(":", 1)[1])
    await _edit_or_answer(cq, f"Scope\n{svc.scope_line()}", scope_kb())


@dp.callback_query(F.data == "sq")
@guard
async def on_scope_queue_list(cq: CallbackQuery):
    queues = await run(svc.list_queues)
    rows = [[InlineKeyboardButton(text=q[:40], callback_data=f"sq:{q}")] for q in queues[:20]]
    rows.append([InlineKeyboardButton(text="« Scope", callback_data="m:scope")])
    await _edit_or_answer(cq, "Queue:", InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("sq:"))
@guard
async def on_scope_queue(cq: CallbackQuery):
    await run(svc.set_scope, None, None, cq.data.split(":", 1)[1])
    await _edit_or_answer(cq, f"Scope\n{svc.scope_line()}", scope_kb())


def job_at(chat_id: int, idx: int) -> dict | None:
    jobs = _jobs.get(chat_id, [])
    return jobs[idx] if 0 <= idx < len(jobs) else None


async def show_jobs(target, query: str = ""):
    chat = target.message.chat if isinstance(target, CallbackQuery) else target.chat
    try:
        jobs = await run(svc.fetch_jobs, None, query)
    except Exception as exc:
        await _edit_or_answer(target, esc(exc), home_kb())
        return
    _jobs[chat.id] = jobs
    nodes_map = await run(svc.nodes_for_jobs, jobs) if jobs else {}
    header = f"Показываю <b>{len(jobs)}</b> jobs"
    kb = section_kb()
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(header, parse_mode="HTML", reply_markup=kb)
            remember(chat.id, target.message)
        except Exception:
            msg = await target.message.answer(header, parse_mode="HTML", reply_markup=kb)
            remember(chat.id, msg)
        await target.answer()
        send = target.message.answer
    else:
        msg = await target.answer(header, parse_mode="HTML", reply_markup=kb)
        remember(chat.id, msg)
        send = target.answer
    if not jobs:
        msg = await send("пусто")
        remember(chat.id, msg)
        return
    for idx, job in enumerate(jobs):
        msg = await send(
            job_card(job, nodes_map.get(job.get("job_name") or ""), idx),
            parse_mode="HTML",
            reply_markup=job_actions_kb(idx),
        )
        remember(chat.id, msg)


async def show_nodes(target, filt: str):
    data = await run(svc.nodes_data, filt)
    rows = data.get("nodes") or []
    free = sum(1 for r in rows if r["used"] == 0)
    partial = sum(1 for r in rows if 0 < r["used"] < r["total"])
    full = sum(1 for r in rows if r["used"] >= r["total"] > 0)
    lines = [
        await home_text(),
        "",
        f"Показываю <b>{len(rows)}</b> nodes ({esc(filt)})",
        f"free {free} · partial {partial} · full {full}",
        "",
    ]
    for r in rows[:50]:
        lines.append(
            f"<b>{r['used']}</b>/{r['total']}  "
            f"eff{r['eff_free']}  {esc(short_node(r['node']))}"
        )
    if len(rows) > 50:
        lines.append(f"… +{len(rows) - 50}")
    if data.get("error"):
        lines.append(esc(data["error"]))
    await _edit_or_answer(target, "\n".join(lines), nodes_kb())


async def show_jupyter(target):
    data = await run(svc.jupyter_data, True)
    rows = data.get("jupyter") or []
    header = f"Показываю <b>{len(rows)}</b> jupyters (running)"
    kb = section_kb()
    chat = target.message.chat if isinstance(target, CallbackQuery) else target.chat
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(header, parse_mode="HTML", reply_markup=kb)
            remember(chat.id, target.message)
        except Exception:
            msg = await target.message.answer(header, parse_mode="HTML", reply_markup=kb)
            remember(chat.id, msg)
        await target.answer()
        send = target.message.answer
    else:
        msg = await target.answer(header, parse_mode="HTML", reply_markup=kb)
        remember(chat.id, msg)
        send = target.answer
    if not rows:
        msg = await send("пусто")
        remember(chat.id, msg)
        return
    for r in rows:
        msg = await send(jupyter_card(r), parse_mode="HTML")
        remember(chat.id, msg)


async def _run(bot: Bot):
    base_cmds = [
        BotCommand(command="start", description="start"),
        BotCommand(command="help", description="help"),
        BotCommand(command="clear", description="clear"),
    ]
    admin_cmds = base_cmds + [
        BotCommand(command="users", description="allow list"),
        BotCommand(command="allow", description="allow user id"),
        BotCommand(command="deny", description="deny user id"),
    ]
    await bot.set_my_commands(base_cmds, scope=BotCommandScopeDefault())
    for admin_id in sorted(cfg.telegram_admins):
        try:
            await bot.set_my_commands(
                admin_cmds, scope=BotCommandScopeChat(chat_id=admin_id)
            )
        except Exception as exc:
            log.warning("set admin commands for %s failed: %s", admin_id, exc)
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    await dp.start_polling(bot)


def main():
    if cfg.creds_missing:
        raise SystemExit(CREDS_MISSING_MSG)
    token = cfg.telegram_bot_token
    if not token:
        raise SystemExit(
            "Set telegram_bot_token in creds.toml or TELEGRAM_BOT_TOKEN env"
        )
    if not cfg.telegram_allow:
        log.warning("telegram_allow empty — all users accepted")
    threading.Thread(target=svc.warm, daemon=True).start()
    proxy = cfg.telegram_proxy or None
    session = AiohttpSession(proxy=proxy) if proxy else None
    bot = Bot(token, session=session) if session else Bot(token)
    log.info(
        "mtop-tg starting · %s · proxy=%s",
        svc.scope_line(),
        "yes" if proxy else "no",
    )
    asyncio.run(_run(bot))


if __name__ == "__main__":
    main()
