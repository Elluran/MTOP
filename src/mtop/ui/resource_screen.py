import curses
import threading
import time
from datetime import datetime, timedelta, timezone

from mtop.cloud import nodes
from mtop.cloud.jobs import delete_job
from mtop.config import config as cfg
from mtop.text_utils import truncate_text, wrap_text
from mtop.ui.action_menu import show_confirmation_dialog
from mtop.ui.notifications import show_notification
from mtop.ui.status_filter_menu import show_filter_menu


def _created(value):
    if not value:
        return "—"
    try:
        created = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "—"
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return created.astimezone(timezone(timedelta(hours=3))).strftime("%m-%d %H:%M")


def _occupants(row):
    users = []
    seen = set()
    for item in row.get("workloads") or []:
        user = item.get("user") or "—"
        if user not in seen:
            seen.add(user)
            users.append(user)
    return ",".join(users)


def _is_foreign_workload(item, job_labels):
    if item.get("kind") == "Job":
        return item.get("task") not in job_labels
    ours = getattr(cfg, "workspace_ns", None)
    ns = item.get("namespace") or ""
    return bool(ours and ns and ns != ours)


def prepare_node_row(row, job_labels=None, job_authors=None):
    """Keep every pod visible; mark jobs missing from our workspace list.

    Job pod ``user_email`` is often the launcher, not the owner — replace it
    with ``job_author`` / the login from the job description when we have it.
    """
    job_labels = dict(job_labels or {})
    job_authors = dict(job_authors or {})
    workloads = []
    for item in row.get("workloads") or []:
        item = dict(item)
        if item.get("kind") == "Job":
            label = job_labels.get(item.get("task"))
            if label:
                item["display_task"] = (
                    f"{label} ({item['task']})"
                    if label != item["task"]
                    else item["task"]
                )
            description = (
                label
                if label and label != item.get("task")
                else item.get("description")
            )
            item["user"] = nodes.owner_label(
                item,
                description=description or "",
                author=job_authors.get(item.get("task")),
            )
        item["foreign"] = _is_foreign_workload(item, job_labels)
        workloads.append(item)
    return dict(row, workloads=workloads)


def jupyter_visible(row, allowed_queues, owner_nodes):
    return nodes.jupyter_visible_for_queues(row, allowed_queues, owner_nodes)


def _node_visible(row, allowed_queues):
    return nodes.node_visible_for_queues(row, allowed_queues)


def _updated_age(timestamp):
    if not timestamp:
        return "never"
    seconds = max(0, int(time.time() - timestamp))
    return f"{seconds}s ago" if seconds < 60 else f"{seconds // 60}m ago"


def _read_query(stdscr, current, on_change=None):
    original = current
    query = current
    stdscr.timeout(-1)
    curses.curs_set(1)
    while True:
        height, width = stdscr.getmaxyx()
        try:
            stdscr.move(height - 1, 0)
            stdscr.clrtoeol()
            stdscr.addstr(
                height - 1,
                0,
                f"Search: {query}"[: max(0, width - 1)],
                curses.color_pair(6),
            )
            stdscr.refresh()
        except curses.error:
            pass
        key = stdscr.getch()
        if key in (10, 13, curses.KEY_ENTER):
            current = query
            break
        if key == 27:
            if on_change:
                on_change(original)
            break
        if key in (curses.KEY_BACKSPACE, 8, 127):
            query = query[:-1]
        elif 32 <= key <= 126:
            query += chr(key)
        if on_change:
            on_change(query)
    curses.curs_set(0)
    stdscr.timeout(200)
    return current


def _node_queue_names(row):
    names = set()
    if row.get("queue"):
        names.add(row["queue"])
    for item in row.get("workloads") or []:
        if item.get("queue"):
            names.add(item["queue"])
    return names


def _filter_nodes(rows, query, occupancy, kind, queue):
    result = []
    query = query.lower()
    for row in rows:
        workloads = row["workloads"]
        used = row["physical_used"]
        total = row["total"]
        if occupancy in ("used", "busy") and not used:
            continue
        if occupancy == "full" and used < total:
            continue
        if occupancy == "partial" and not 0 < used < total:
            continue
        if occupancy == "free" and used:
            continue
        if queue != "ALL" and queue not in _node_queue_names(row):
            continue
        if kind != "ALL" and not any(item["kind"] == kind for item in workloads):
            continue
        haystack = " ".join(
            [row["node"], row["queue"]]
            + [
                f"{item.get('display_task', item['task'])} "
                f"{item['user']} {item['kind']} {item.get('queue', '')}"
                for item in workloads
            ]
        ).lower()
        if query and query not in haystack:
            continue
        result.append(row)
    return result


def _filter_jupyter(rows, query, running_only, queue):
    result = []
    query = query.lower()
    for row in rows:
        if running_only and row["status"].lower() != "running":
            continue
        if queue != "ALL" and queue not in (row["queue"], row.get("node_queue")):
            continue
        searchable_row = dict(row)
        searchable_row["description"] = row.get("description") or "MISSING"
        haystack = " ".join(
            str(searchable_row.get(key, ""))
            for key in (
                "task",
                "description",
                "status",
                "node",
                "queue",
                "node_queue",
                "user",
                "instance_type",
            )
        ).lower()
        if query and query not in haystack:
            continue
        result.append(row)
    return result


def _draw_tabs(stdscr, mode, width):
    labels = [
        ("jobs", "1 Jobs"),
        ("nodes", "2 Nodes"),
        ("jupyter", "3 Jupyters"),
    ]
    x = 0
    for key, label in labels:
        text = f" {label} "
        attr = (
            curses.color_pair(1)
            if key == mode
            else curses.color_pair(2) | curses.A_BOLD
        )
        if x + len(text) < width:
            stdscr.addstr(0, x, text, attr)
        x += len(text) + 1


def _draw_nodes(stdscr, rows, selected, start_row, width, height):
    who_w = max(16, width - 56)
    header = f"{'Node':<22} {'Queue':<16} {'Used':>7}     {'Who':<{who_w}}"
    stdscr.addstr(start_row, 0, header[: max(0, width - 1)], curses.color_pair(3))
    visible = max(1, height - start_row - 2)
    offset = max(0, selected - visible + 1)
    for index, row in enumerate(rows[offset : offset + visible], start=offset):
        used = f"{row['physical_used']}/{row['total']}"
        who = truncate_text(_occupants(row) or "—", who_w)
        text = (
            f"{truncate_text(row['node'], 22):<22} "
            f"{truncate_text(row['queue'], 16):<16} "
            f"{used:>7}     {who:<{who_w}}"
        )
        attr = curses.color_pair(1) if index == selected else curses.color_pair(2)
        try:
            stdscr.addstr(
                start_row + 1 + index - offset,
                0,
                text.ljust(max(0, width - 1))[: max(0, width - 1)],
                attr,
            )
        except curses.error:
            pass


def _draw_jupyter(stdscr, rows, selected, start_row, width, height):
    name_w = 36
    desc_w = 14
    owner_w = 22
    header = (
        f"{'Name':<{name_w}} {'Description':<{desc_w}} {'Status':<10} "
        f"{'Node':<16} {'GPU':>3} {'Queue':<14} {'Node Queue':<14} "
        f"{'Owner':<{owner_w}} {'Created':<11}"
    )
    stdscr.addstr(start_row, 0, header[: max(0, width - 1)], curses.color_pair(3))
    visible = max(1, height - start_row - 2)
    offset = max(0, selected - visible + 1)
    for index, row in enumerate(rows[offset : offset + visible], start=offset):
        description = row.get("description") or "MISSING"
        marker = ">" if index == selected else " "
        text = (
            f"{marker}{truncate_text(row['task'], name_w - 1):<{name_w - 1}} "
            f"{truncate_text(description, desc_w):<{desc_w}} "
            f"{truncate_text(row['status'], 10):<10} "
            f"{truncate_text(row['node'] or '—', 16):<16} "
            f"{row['gpu']:>3} {truncate_text(row['queue'], 14):<14} "
            f"{truncate_text(row.get('node_queue') or '—', 14):<14} "
            f"{truncate_text(row.get('user') or '—', owner_w):<{owner_w}} "
            f"{_created(row.get('created_at')):<11}"
        )
        try:
            y = start_row + 1 + index - offset
            stdscr.addstr(
                y,
                0,
                text.ljust(max(0, width - 1))[: max(0, width - 1)],
                curses.color_pair(2),
            )
            if not row.get("description"):
                description_x = name_w + 1
                stdscr.addstr(
                    y,
                    description_x,
                    description[: max(0, min(desc_w, width - description_x - 1))],
                    curses.color_pair(5) | curses.A_BOLD,
                )
        except curses.error:
            pass


def _show_jupyter_menu(stdscr, row, on_action=None):
    height, width = stdscr.getmaxyx()
    if height < 14 or width < 22:
        show_notification(stdscr, "Terminal is too small for notebook details")
        return
    status = (row.get("status") or "").lower()
    can_pause = status in {
        "running",
        "waiting",
        "warning",
        "creating",
        "resuming",
        "pulling",
        "fixing",
    }
    can_resume = status.startswith("paused") or status in {"error", "pausing"}
    options = []
    if can_pause:
        options.append("Pause notebook")
    if can_resume:
        options.append("Resume notebook")
    options.append("Close")

    menu_width = max(20, min(88, width - 2))
    content_width = max(1, menu_width - 4)
    details = [
        f"Description: {row.get('description') or 'MISSING'}",
        f"Status: {row.get('status') or '—'}",
        f"Node: {row.get('node') or '—'}",
        f"Queue (workload): {row.get('queue') or '—'}",
        f"Node queue: {row.get('node_queue') or '—'}",
        f"GPU: {row.get('gpu', '—')}",
        f"Owner: {row.get('user') or '—'}",
        f"Instance: {row.get('instance_type') or '—'}",
        f"Created: {row.get('created_at') or '—'}",
    ]
    details = details[: max(1, height - len(options) - 8)]
    menu_height = min(height, len(details) + len(options) + 7)
    menu_y = (height - menu_height) // 2
    menu_x = (width - menu_width) // 2
    menu_win = curses.newwin(menu_height, menu_width, menu_y, menu_x)
    menu_win.keypad(True)
    menu_win.box()

    current_line = 1
    menu_win.addstr(
        current_line, 2, "Jupyter details", curses.color_pair(3) | curses.A_BOLD
    )
    current_line += 1
    for line in wrap_text(row.get("task") or "—", content_width)[:2]:
        menu_win.addstr(current_line, 2, line, curses.color_pair(2) | curses.A_BOLD)
        current_line += 1
    for line in details:
        for wrapped in wrap_text(line, content_width)[:2]:
            menu_win.addstr(current_line, 2, wrapped, curses.color_pair(2))
            current_line += 1
    current_line += 1
    selected_option_idx = 0

    def notify_result(action, result):
        if not isinstance(result, dict):
            show_notification(stdscr, f"{action} failed: invalid API response")
            return
        error = result.get("error_message") or result.get("detail")
        if error or result.get("status_code"):
            show_notification(stdscr, f"{action} failed: {error or 'API error'}")
        else:
            show_notification(stdscr, f"{action} requested")
            if on_action:
                on_action()

    while True:
        for i, option in enumerate(options):
            color = (
                curses.color_pair(1)
                if i == selected_option_idx
                else curses.color_pair(2)
            )
            menu_win.addstr(
                current_line + i,
                2,
                f"{i + 1}. {option}".ljust(content_width)[:content_width],
                color | curses.A_BOLD,
            )
        menu_win.refresh()
        key = menu_win.getch()
        if key == curses.KEY_UP and selected_option_idx > 0:
            selected_option_idx -= 1
        elif key == curses.KEY_DOWN and selected_option_idx < len(options) - 1:
            selected_option_idx += 1
        elif key in (10, 13, curses.KEY_ENTER):
            choice = options[selected_option_idx]
            if choice == "Close":
                break
            notebook_id = row.get("id")
            if not notebook_id:
                show_notification(stdscr, "Notebook id is missing")
                break
            menu_win.clear()
            del menu_win
            if choice == "Pause notebook":
                if show_confirmation_dialog(
                    stdscr,
                    row.get("task") or notebook_id,
                    title="Confirm Pause",
                    prompt="Pause notebook:",
                ):
                    notify_result("Pause", nodes.pause_notebook(notebook_id))
                return
            if choice == "Resume notebook":
                namespace = row.get("namespace") or getattr(cfg, "workspace_ns", None)
                instance_type = row.get("instance_type")
                if not namespace:
                    show_notification(
                        stdscr,
                        "Namespace missing; set workspace_ns in config.toml",
                    )
                    return
                if not instance_type or instance_type == "—":
                    instance_type = "free.0gpu"
                if show_confirmation_dialog(
                    stdscr,
                    row.get("task") or notebook_id,
                    title="Confirm Resume",
                    prompt="Resume notebook:",
                ):
                    notify_result(
                        "Resume",
                        nodes.resume_notebook(
                            notebook_id,
                            namespace,
                            region=cfg.region,
                            instance_type=instance_type,
                        ),
                    )
                return
        elif key == 27:
            break
        elif key in [ord(str(i)) for i in range(1, len(options) + 1)]:
            selected_option_idx = int(chr(key)) - 1

    menu_win.clear()
    del menu_win


def _show_details(stdscr, title, lines):
    scroll = 0
    stdscr.timeout(-1)
    while True:
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        visible = max(1, height - 3)
        scroll = min(scroll, max(0, len(lines) - visible))
        try:
            stdscr.addstr(
                0,
                0,
                title[: max(0, width - 1)],
                curses.color_pair(3) | curses.A_BOLD,
            )
            for index, line in enumerate(lines[scroll : scroll + visible]):
                stdscr.addstr(
                    1 + index,
                    1,
                    line[: max(0, width - 2)],
                    curses.color_pair(2),
                )
            stdscr.addstr(
                height - 1,
                1,
                "↑↓ scroll · Esc close"[: max(0, width - 2)],
                curses.color_pair(6),
            )
        except curses.error:
            pass
        stdscr.refresh()
        key = stdscr.getch()
        if key == 27:
            break
        if key == curses.KEY_UP:
            scroll = max(0, scroll - 1)
        elif key == curses.KEY_DOWN:
            scroll = min(max(0, len(lines) - visible), scroll + 1)
        elif key == curses.KEY_PPAGE:
            scroll = max(0, scroll - visible)
        elif key == curses.KEY_NPAGE:
            scroll = min(max(0, len(lines) - visible), scroll + visible)
    stdscr.timeout(200)


def _notify_api(stdscr, action, result, on_action=None):
    if not isinstance(result, dict):
        show_notification(stdscr, f"{action} failed: invalid API response")
        return
    error = result.get("error_message") or result.get("detail")
    status = result.get("status_code")
    if error or status:
        extra = f" (HTTP {status})" if status and not error else ""
        show_notification(stdscr, f"{action} failed: {error or 'API error'}{extra}")
        return
    show_notification(stdscr, f"{action} requested")
    if on_action:
        on_action()


def _show_node_details(stdscr, row, on_action=None):
    workloads = list(row.get("workloads") or [])
    selected = 0
    stdscr.timeout(-1)
    while True:
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        header = [
            row["node"],
            f"Queue: {row['queue']}",
            (
                f"GPU: physical {row['physical_used']}/{row['total']} · "
                f"reclaimable {row['reclaimable']} · "
                f"effective free {row['effective_free']}"
            ),
        ]
        if row.get("external_gpu"):
            header.append(
                f"Unattributed allocation: {row['external_gpu']} GPU "
                "(Cloud reports allocated; no live workload identity)"
            )
        lines = []
        if not workloads and not row.get("external_gpu"):
            lines.append("No active workloads")
        for item in workloads:
            task = item.get("display_task", item["task"])
            mark = "*" if item.get("foreign") else " "
            lines.append(
                f"{mark}{item['kind']:<7} {item['gpu']} GPU  {task}  "
                f"{item['user']}  [{item['status']}]  {item['queue']}"
            )
        body_start = len(header) + 1
        visible = max(1, height - body_start - 2)
        offset = max(0, selected - visible + 1)
        try:
            for index, text in enumerate(header):
                attr = curses.color_pair(3) | curses.A_BOLD if index == 0 else curses.color_pair(2)
                stdscr.addstr(index, 0, text[: max(0, width - 1)], attr)
            for index, line in enumerate(lines[offset : offset + visible], start=offset):
                attr = (
                    curses.color_pair(1)
                    if workloads and index == selected
                    else curses.color_pair(2)
                )
                stdscr.addstr(
                    body_start + index - offset,
                    0,
                    line.ljust(max(0, width - 1))[: max(0, width - 1)],
                    attr,
                )
            footer = (
                "↑↓ select · Enter stop job / pause jupyter · Esc back"
                if workloads
                else "Esc back"
            )
            stdscr.addstr(
                height - 1,
                0,
                footer[: max(0, width - 1)],
                curses.color_pair(6),
            )
        except curses.error:
            pass
        stdscr.refresh()
        key = stdscr.getch()
        if key == 27:
            break
        if key == curses.KEY_UP and selected > 0:
            selected -= 1
        elif key == curses.KEY_DOWN and selected < max(0, len(workloads) - 1):
            selected += 1
        elif key in (10, 13, curses.KEY_ENTER) and workloads:
            item = workloads[selected]
            kind = item.get("kind")
            if kind == "Job":
                job_name = item.get("task")
                if not job_name:
                    show_notification(stdscr, "Job name is missing")
                    continue
                prompt = (
                    "Stop this job (may fail for another workspace):"
                    if item.get("foreign")
                    else "Are you sure you want to stop:"
                )
                if not show_confirmation_dialog(
                    stdscr,
                    f"{job_name}  ({item.get('user') or '—'})",
                    prompt=prompt,
                ):
                    continue
                _notify_api(
                    stdscr,
                    "Stop",
                    delete_job(
                        job_name,
                        cfg.region,
                        cfg.workspace_api_key,
                        cfg.workspace_id,
                    ),
                    on_action,
                )
                break
            if kind == "Jupyter":
                _show_jupyter_menu(stdscr, item, on_action=on_action)
                break
    stdscr.timeout(200)


def _sort_rows(rows, mode, sort_gpu_desc):
    if mode == "nodes":
        return sorted(
            rows,
            key=lambda row: (
                int(row.get("physical_used") or 0),
                row.get("node") or "",
            ),
            reverse=sort_gpu_desc,
        )
    return sorted(
        rows,
        key=lambda row: (
            int(row.get("gpu") or 0),
            row.get("task") or "",
        ),
        reverse=sort_gpu_desc,
    )


def show_resource_screen(
    stdscr,
    initial_mode,
    allocation_name=None,
    allowed_queues=None,
    job_labels=None,
    job_authors=None,
    jobs=None,
):
    mode = initial_mode
    allowed_queues = (
        None if allowed_queues is None else set(allowed_queues)
    )
    job_labels = dict(job_labels or {})
    job_authors = dict(job_authors or {})
    jobs = list(jobs or [])
    snapshot = None
    selected = {"nodes": 0, "jupyter": 0}
    query = {"nodes": "", "jupyter": ""}
    occupancy = "all"
    kind = "ALL"
    running_only = True
    sort_gpu_desc = True
    queue_index = {"nodes": 0, "jupyter": 0}
    refresh = {"pending": False, "data": None}
    refresh_lock = threading.Lock()
    last_scheduled = 0.0

    def load(force=False):
        nonlocal last_scheduled
        with refresh_lock:
            if refresh["pending"]:
                return
            refresh["pending"] = True
            last_scheduled = time.time()

        def worker():
            data = None
            try:
                data = nodes.get_cluster_snapshot(
                    allocation_name,
                    force=force,
                    queue_names=nodes.occupancy_queue_names(),
                )
                with refresh_lock:
                    refresh["data"] = data
                if any(
                    not row.get("workloads") and row.get("physical_used")
                    for row in data.get("nodes") or []
                ):
                    data = nodes.attach_jobs_to_snapshot(data, jobs)
            except Exception as exc:
                data = data or {
                    "nodes": [],
                    "jupyter": [],
                    "capacity_updated_at": 0,
                    "inventory_updated_at": 0,
                    "error": str(exc),
                }
            finally:
                with refresh_lock:
                    refresh["data"] = data
                    refresh["pending"] = False

        threading.Thread(target=worker, daemon=True).start()

    stdscr.keypad(True)
    stdscr.nodelay(False)
    stdscr.timeout(200)
    load()

    def draw_rows(rows, queue, pending):
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        try:
            _draw_tabs(stdscr, mode, width)
        except curses.error:
            pass

        if snapshot is None:
            message = "Loading cluster data..." if pending else "No cluster data"
            try:
                stdscr.addstr(
                    2,
                    1,
                    message[: max(0, width - 2)],
                    curses.color_pair(6),
                )
            except curses.error:
                pass
        else:
            if mode == "nodes":
                filter_text = (
                    f"state:{occupancy} type:{kind} queue:{queue} "
                    f"sort:{'desc' if sort_gpu_desc else 'asc'} "
                    f"updated:{_updated_age(snapshot['inventory_updated_at'])}"
                )
            else:
                filter_text = (
                    f"{'running' if running_only else 'all'} queue:{queue} "
                    f"sort:{'desc' if sort_gpu_desc else 'asc'} "
                    f"updated:{_updated_age(snapshot['inventory_updated_at'])}"
                )
            if query[mode]:
                filter_text += f" search:{query[mode]}"
            if snapshot.get("error"):
                err = str(snapshot["error"]).replace("\n", " ")
                if "429" in err or "rate limit" in err.lower():
                    err = "pods rate-limited; cached identities"
                filter_text += f" · {err}"
            try:
                stdscr.addstr(
                    2,
                    0,
                    filter_text[: max(0, width - 1)],
                    curses.color_pair(6),
                )
            except curses.error:
                pass

        selected[mode] = min(selected[mode], max(0, len(rows) - 1))
        footer = (
            "↑↓ select · Enter details/stop · Tab/f filters · </> GPU sort · "
            "/ search · r refresh · 1/2/3 views · Ctrl+C quit"
        )
        try:
            if mode == "nodes":
                _draw_nodes(stdscr, rows, selected[mode], 4, width, height)
            else:
                _draw_jupyter(stdscr, rows, selected[mode], 4, width, height)
            stdscr.addstr(
                height - 1,
                0,
                footer[: max(0, width - 1)],
                curses.color_pair(6),
            )
        except curses.error:
            pass
        stdscr.refresh()

    while True:
        with refresh_lock:
            if refresh["data"] is not None:
                snapshot = refresh["data"]
                refresh["data"] = None
            pending = refresh["pending"]

        if time.time() - last_scheduled >= 20:
            load()

        if snapshot is None:
            rows = []
            queues = ["ALL"]
            queue = "ALL"
            all_rows = []
        else:
            all_rows = snapshot[mode]
            # Discovery may finish in the snapshot worker after this screen
            # opened. Include its owners on this render, without reopening it.
            visible_queues = (
                None if allowed_queues is None
                else allowed_queues | set(nodes.owner_queue_names())
            )
            owner_nodes = {
                row["node"]
                for row in snapshot.get("nodes") or []
                if _node_visible(row, visible_queues)
            }
            if mode == "nodes":
                if visible_queues is not None:
                    all_rows = [
                        row for row in all_rows if _node_visible(row, visible_queues)
                    ]
                all_rows = [
                    prepare_node_row(row, job_labels, job_authors) for row in all_rows
                ]
            else:
                all_rows = [
                    row
                    for row in all_rows
                    if jupyter_visible(row, visible_queues, owner_nodes)
                ]
            if mode == "nodes":
                queues = ["ALL"] + sorted(
                    {name for row in all_rows for name in _node_queue_names(row)}
                    | nodes.occupancy_queue_names()
                )
            else:
                queues = ["ALL"] + sorted(
                    {
                        row[key] for row in all_rows for key in ("queue", "node_queue")
                        if row.get(key) and row[key] != "—"
                    }
                    | nodes.occupancy_queue_names()
                )
            queue_index[mode] %= len(queues)
            queue = queues[queue_index[mode]]
            if mode == "nodes":
                rows = _filter_nodes(
                    all_rows,
                    query[mode],
                    occupancy,
                    kind,
                    queue,
                )
            else:
                rows = _filter_jupyter(
                    all_rows,
                    query[mode],
                    running_only,
                    queue,
                )
            rows = _sort_rows(rows, mode, sort_gpu_desc)
        draw_rows(rows, queue, pending)

        key = stdscr.getch()
        if key == 3:
            return "quit"
        if key == ord("1") or key == 27:
            return "jobs"
        if key == ord("2"):
            mode = "nodes"
        elif key == ord("3"):
            mode = "jupyter"
        elif key == curses.KEY_UP and selected[mode] > 0:
            selected[mode] -= 1
        elif key == curses.KEY_DOWN and selected[mode] < len(rows) - 1:
            selected[mode] += 1
        elif key in (10, 13, curses.KEY_ENTER) and rows:
            if mode == "nodes":
                _show_node_details(
                    stdscr,
                    rows[selected[mode]],
                    on_action=lambda: load(force=True),
                )
                stdscr.nodelay(False)
                stdscr.timeout(200)
            else:
                _show_jupyter_menu(
                    stdscr,
                    rows[selected[mode]],
                    on_action=lambda: load(force=True),
                )
                stdscr.nodelay(False)
                stdscr.timeout(200)
        elif key == ord("<"):
            sort_gpu_desc = False
            selected[mode] = 0
        elif key == ord(">"):
            sort_gpu_desc = True
            selected[mode] = 0
        elif key == ord("/"):
            def apply_live_query(value):
                query[mode] = value
                if mode == "nodes":
                    live_rows = _filter_nodes(
                        all_rows,
                        value,
                        occupancy,
                        kind,
                        queue,
                    )
                else:
                    live_rows = _filter_jupyter(
                        all_rows,
                        value,
                        running_only,
                        queue,
                    )
                live_rows = _sort_rows(live_rows, mode, sort_gpu_desc)
                selected[mode] = 0
                draw_rows(live_rows, queue, pending)

            query[mode] = _read_query(
                stdscr,
                query[mode],
                on_change=apply_live_query,
            )
            selected[mode] = 0
        elif key in (ord("r"), ord("R")):
            load(force=True)
        elif key in (ord("c"), ord("C")):
            queue_index[mode] = (queue_index[mode] + 1) % len(queues)
            selected[mode] = 0
        elif key in (ord("f"), ord("F"), ord("\t")):
            if mode == "nodes":
                states = ["all", "used", "full", "partial", "free"]
                kinds = ["ALL", "Job", "Jupyter"]

                def apply_nodes_filter(selection):
                    nonlocal occupancy, kind
                    occupancy = next(
                        (
                            value
                            for section, value in selection
                            if section == 0
                        ),
                        occupancy,
                    )
                    kind = next(
                        (
                            value
                            for section, value in selection
                            if section == 1
                        ),
                        kind,
                    )
                    queue_name = next(
                        (
                            value
                            for section, value in selection
                            if section == 2
                        ),
                        queues[queue_index[mode]],
                    )
                    queue_index[mode] = queues.index(queue_name)
                    selected[mode] = 0
                    live_rows = _filter_nodes(
                        all_rows,
                        query[mode],
                        occupancy,
                        kind,
                        queue_name,
                    )
                    live_rows = _sort_rows(live_rows, mode, sort_gpu_desc)
                    draw_rows(live_rows, queue_name, pending)

                result = show_filter_menu(
                    stdscr,
                    [
                        ("State", states),
                        ("Type", kinds),
                        ("Queue", queues),
                    ],
                    {
                        (0, occupancy),
                        (1, kind),
                        (2, queues[queue_index[mode]]),
                    },
                    radio_sections={0, 1, 2},
                    on_change=apply_nodes_filter,
                )
                apply_nodes_filter(result)
            else:
                status_options = ["running", "all"]

                def apply_jupyter_filter(selection):
                    nonlocal running_only
                    status = next(
                        (
                            value
                            for section, value in selection
                            if section == 0
                        ),
                        "running" if running_only else "all",
                    )
                    running_only = status == "running"
                    queue_name = next(
                        (
                            value
                            for section, value in selection
                            if section == 1
                        ),
                        queues[queue_index[mode]],
                    )
                    queue_index[mode] = queues.index(queue_name)
                    selected[mode] = 0
                    live_rows = _filter_jupyter(
                        all_rows,
                        query[mode],
                        running_only,
                        queue_name,
                    )
                    live_rows = _sort_rows(live_rows, mode, sort_gpu_desc)
                    draw_rows(live_rows, queue_name, pending)

                result = show_filter_menu(
                    stdscr,
                    [
                        ("Status", status_options),
                        ("Queue", queues),
                    ],
                    {
                        (0, "running" if running_only else "all"),
                        (1, queues[queue_index[mode]]),
                    },
                    radio_sections={0, 1},
                    on_change=apply_jupyter_filter,
                )
                apply_jupyter_filter(result)
            stdscr.nodelay(False)
            stdscr.timeout(200)
            selected[mode] = 0
        elif key in (ord("t"), ord("T")) and mode == "nodes":
            kinds = ["ALL", "Job", "Jupyter"]
            kind = kinds[(kinds.index(kind) + 1) % len(kinds)]
            selected[mode] = 0
