import curses
import threading
import time
from datetime import datetime, timezone

from mtop.cloud import nodes
from mtop.config import config as cfg
from mtop.text_utils import truncate_text, wrap_text
from mtop.ui.action_menu import show_confirmation_dialog
from mtop.ui.constants import (
    KEY_CTRL_C,
    KEY_ENTER_CHARS,
    KEY_ESC,
    PAIR_ERROR,
    PAIR_HEADER,
    PAIR_INFO,
    PAIR_NORMAL,
    PAIR_SELECTED,
)
from mtop.ui.draw_utils import draw_screen_header, restore_poll_mode, safe_addstr
from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction, window_coords
from mtop.ui.notifications import show_notification
from mtop.ui.status_filter_menu import show_filter_menu
from mtop.ui.tabs import draw_hints, draw_tabs, hint_at, tab_at, tab_for_number

# Rows: header (0-1), filter/status line (2), table header (4).
STATUS_ROW = 2
TABLE_TOP = 4

# Footer hint actions mapped to the keypress that triggers them, so a click
# can be dispatched through the normal key handling of the view.
HINT_KEYS = {
    "filters": ord("f"),
    "search": ord("/"),
    "refresh": ord("r"),
}


def _age(value):
    if not value:
        return "—"
    try:
        created = datetime.fromisoformat(value.replace("Z", "+00:00"))
        seconds = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
    except (TypeError, ValueError):
        return "—"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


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
                curses.color_pair(PAIR_INFO)
            )
            stdscr.refresh()
        except curses.error:
            pass
        key = stdscr.getch()
        if key in (*KEY_ENTER_CHARS, curses.KEY_ENTER):
            current = query
            break
        if key == KEY_ESC:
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
        if queue != "ALL" and row["queue"] != queue:
            continue
        if kind != "ALL" and not any(item["kind"] == kind for item in workloads):
            continue
        haystack = " ".join(
            [row["node"], row["queue"]]
            + [
                f"{item.get('display_task', item['task'])} "
                f"{item.get('user') or ''} {item['kind']}"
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
        if queue != "ALL" and row["queue"] != queue:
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
                "user",
                "instance_type"
            )
        ).lower()
        if query and query not in haystack:
            continue
        result.append(row)
    return result


def _visible_offset(selected, start_row, height):
    """First row index drawn by the tables, given the selected one.

    Both tables scroll by keeping the selected row on screen; the click
    hit-testing below has to reproduce their arithmetic.
    """
    visible = max(1, height - start_row - 2)
    return max(0, selected - visible + 1), visible


def _row_at(click_y, selected, row_count, start_row, height):
    """Index of the table row under a click at ``click_y``, else None."""
    offset, visible = _visible_offset(selected, start_row, height)
    line = click_y - start_row - 1
    if not 0 <= line < visible:
        return None
    index = offset + line
    return index if index < row_count else None


def _draw_nodes(stdscr, rows, selected, start_row, width, height):
    header = (
        f"{'Node':<22} {'Queue':<18} {'Used':>7} {'Free':>7} "
        f"{'Eff':>7} {'Workloads':>9}"
    )
    stdscr.addstr(start_row, 0, header[: max(0, width - 1)], curses.color_pair(PAIR_HEADER))
    offset, visible = _visible_offset(selected, start_row, height)
    for index, row in enumerate(rows[offset : offset + visible], start=offset):
        used = f"{row['physical_used']}/{row['total']}"
        workload_count = str(len(row["workloads"]))
        if row.get("external_gpu"):
            workload_count += "+"
        text = (
            f"{truncate_text(row['node'], 22):<22} "
            f"{truncate_text(row['queue'], 18):<18} "
            f"{used:>7} {row['physical_free']:>7} "
            f"{row['effective_free']:>7} {workload_count:>9}"
        )
        attr = curses.color_pair(PAIR_SELECTED) if index == selected else curses.color_pair(PAIR_NORMAL)
        safe_addstr(stdscr, start_row + 1 + index - offset, 0, text.ljust(max(0, width - 1))[: max(0, width - 1)], attr)


# (header, value); each column is sized to its longest value, never narrower
# than its own header.
_JUPYTER_COLUMNS = (
    ("Name", lambda row: row["task"]),
    ("Description", lambda row: row.get("description") or "MISSING"),
    ("Status", lambda row: row["status"]),
    ("Node", lambda row: row["node"] or "—"),
    ("GPU", lambda row: row["gpu"]),
    ("Queue", lambda row: row["queue"]),
    ("Owner", lambda row: row["user"]),
    ("Age", lambda row: _age(row["created_at"])),
)

# Only used when the content-sized table does not fit the terminal: these two
# give up width (widest first) so the trailing columns stay visible.
_JUPYTER_SHRINKABLE = {"Description": 12, "Name": 20}


def _jupyter_widths(rows, width):
    widths = {
        header: max(len(header), max((len(str(value(row) or "")) for row in rows), default=0))
        for header, value in _JUPYTER_COLUMNS
    }
    separators = len(_JUPYTER_COLUMNS) - 1
    overflow = sum(widths.values()) + separators - max(0, width - 1)
    while overflow > 0:
        header = max(
            (h for h, floor in _JUPYTER_SHRINKABLE.items() if widths[h] > floor),
            key=lambda h: widths[h],
            default=None,
        )
        if header is None:
            break
        take = min(overflow, widths[header] - _JUPYTER_SHRINKABLE[header])
        widths[header] -= take
        overflow -= take
    return widths


def _draw_jupyter(stdscr, rows, selected, start_row, width, height):
    widths = _jupyter_widths(rows, width)
    name_w = widths["Name"]
    desc_w = widths["Description"]
    header = (
        f"{'Name':<{name_w}} {'Description':<{desc_w}} "
        f"{'Status':<{widths['Status']}} {'Node':<{widths['Node']}} "
        f"{'GPU':>{widths['GPU']}} {'Queue':<{widths['Queue']}} "
        f"{'Owner':<{widths['Owner']}} {'Age':>{widths['Age']}}"
    )
    stdscr.addstr(start_row, 0, header[: max(0, width - 1)], curses.color_pair(PAIR_HEADER))
    offset, visible = _visible_offset(selected, start_row, height)
    for index, row in enumerate(rows[offset : offset + visible], start=offset):
        description = row.get("description") or "MISSING"
        is_selected = index == selected
        text = (
            f"{truncate_text(row['task'], name_w):<{name_w}} "
            f"{truncate_text(description, desc_w):<{desc_w}} "
            f"{truncate_text(row['status'], widths['Status']):<{widths['Status']}} "
            f"{truncate_text(row['node'] or '—', widths['Node']):<{widths['Node']}} "
            f"{row['gpu']:>{widths['GPU']}} "
            f"{truncate_text(row['queue'], widths['Queue']):<{widths['Queue']}} "
            f"{truncate_text(row['user'], widths['Owner']):<{widths['Owner']}} "
            f"{_age(row['created_at']):>{widths['Age']}}"
        )
        y = start_row + 1 + index - offset
        attr = curses.color_pair(PAIR_SELECTED) if is_selected else curses.color_pair(PAIR_NORMAL)
        safe_addstr(stdscr, y, 0, text.ljust(max(0, width - 1))[: max(0, width - 1)], attr)
        if not row.get("description") and not is_selected:
            description_x = name_w + 1
            safe_addstr(
                stdscr,
                y,
                description_x,
                description[: max(0, min(desc_w, width - description_x - 1))],
                curses.color_pair(PAIR_ERROR) | curses.A_BOLD
            )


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
        f"Queue: {row.get('queue') or '—'}",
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
        current_line, 2, "Jupyter details", curses.color_pair(PAIR_HEADER) | curses.A_BOLD
    )
    current_line += 1
    for line in wrap_text(row.get("task") or "—", content_width)[:2]:
        menu_win.addstr(current_line, 2, line, curses.color_pair(PAIR_NORMAL) | curses.A_BOLD)
        current_line += 1
    for line in details:
        for wrapped in wrap_text(line, content_width)[:2]:
            menu_win.addstr(current_line, 2, wrapped, curses.color_pair(PAIR_NORMAL))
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
                curses.color_pair(PAIR_SELECTED)
                if i == selected_option_idx
                else curses.color_pair(PAIR_NORMAL)
            )
            menu_win.addstr(
                current_line + i,
                2,
                f"{i + 1}. {option}".ljust(content_width)[:content_width],
                color | curses.A_BOLD
            )
        menu_win.refresh()
        key = menu_win.getch()
        activated = None
        if key == curses.KEY_UP and selected_option_idx > 0:
            selected_option_idx -= 1
        elif key == curses.KEY_DOWN and selected_option_idx < len(options) - 1:
            selected_option_idx += 1
        elif key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction < 0 and selected_option_idx > 0:
                selected_option_idx -= 1
            elif direction > 0 and selected_option_idx < len(options) - 1:
                selected_option_idx += 1
            elif direction == 0 and event is not None and is_left_click(event[2]):
                coords = window_coords(menu_win, event[0], event[1])
                if coords is not None:
                    wy, wx = coords
                    option_idx = wy - current_line
                    if 0 < wx < menu_width - 1 and 0 <= option_idx < len(options):
                        selected_option_idx = option_idx
                        activated = option_idx
        elif key in (*KEY_ENTER_CHARS, curses.KEY_ENTER):
            activated = selected_option_idx
        elif key == KEY_ESC:
            break
        elif key in [ord(str(i)) for i in range(1, len(options) + 1)]:
            selected_option_idx = int(chr(key)) - 1

        if activated is not None:
            choice = options[activated]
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
                    prompt="Pause notebook:"
                ):
                    notify_result("Pause", nodes.pause_notebook(notebook_id))
                return
            if choice == "Resume notebook":
                namespace = row.get("namespace") or getattr(cfg, "workspace_ns", None)
                instance_type = row.get("instance_type")
                if not namespace:
                    show_notification(
                        stdscr,
                        "Namespace missing; set workspace_ns in config.toml"
                    )
                    return
                if not instance_type or instance_type == "—":
                    instance_type = "free.0gpu"
                if show_confirmation_dialog(
                    stdscr,
                    row.get("task") or notebook_id,
                    title="Confirm Resume",
                    prompt="Resume notebook:"
                ):
                    notify_result(
                        "Resume",
                        nodes.resume_notebook(
                            notebook_id,
                            namespace,
                            region=cfg.region,
                            instance_type=instance_type
                        )
                    )
                return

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
        safe_addstr(stdscr, 0, 0, title[: max(0, width - 1)], curses.color_pair(PAIR_HEADER) | curses.A_BOLD)
        for index, line in enumerate(lines[scroll : scroll + visible]):
            safe_addstr(stdscr, 1 + index, 1, line[: max(0, width - 2)], curses.color_pair(PAIR_NORMAL))
        safe_addstr(stdscr, height - 1, 1, "↑↓ scroll · Esc close"[: max(0, width - 2)], curses.color_pair(PAIR_INFO))
        stdscr.refresh()
        key = stdscr.getch()
        if key == KEY_ESC:
            break
        if key == curses.KEY_UP:
            scroll = max(0, scroll - 1)
        elif key == curses.KEY_DOWN:
            scroll = min(max(0, len(lines) - visible), scroll + 1)
        elif key == curses.KEY_MOUSE:
            direction = wheel_direction()
            if direction < 0:
                scroll = max(0, scroll - 3)
            elif direction > 0:
                scroll = min(max(0, len(lines) - visible), scroll + 3)
        elif key == curses.KEY_PPAGE:
            scroll = max(0, scroll - visible)
        elif key == curses.KEY_NPAGE:
            scroll = min(max(0, len(lines) - visible), scroll + visible)
    stdscr.timeout(200)


def _show_node_details(stdscr, row):
    lines = [
        f"Queue: {row['queue']}",
        (
            f"GPU: physical {row['physical_used']}/{row['total']} · "
            f"reclaimable {row['reclaimable']} · "
            f"effective free {row['effective_free']}"
        ),
        "",
    ]
    for item in row["workloads"]:
        task = item.get("display_task", item["task"])
        user = f"{item['user']}  " if item.get("user") else ""
        lines.append(
            f"{item['kind']:<7} {item['gpu']} GPU  {task}  "
            f"{user}[{item['status']}]  {item['queue']}"
        )
    if row.get("external_gpu"):
        lines.append(f"Other/external pods: {row['external_gpu']} GPU")
    if not row["workloads"] and not row.get("external_gpu"):
        lines.append("No active workloads")
    _show_details(stdscr, row["node"], lines)


def _sort_rows(rows, mode, sort_gpu_desc):
    if mode == "nodes":
        return sorted(
            rows,
            key=lambda row: (
                int(row.get("physical_used") or 0),
                row.get("node") or ""
            ),
            reverse=sort_gpu_desc
        )
    return sorted(
        rows,
        key=lambda row: (
            int(row.get("gpu") or 0),
            row.get("task") or ""
        ),
        reverse=sort_gpu_desc
    )


def show_resource_screen(
    stdscr,
    initial_mode,
    allocation_name=None,
    allowed_queues=None,
    job_labels=None,
    header="MTOP"
):
    mode = initial_mode
    allowed_queues = (
        None if allowed_queues is None else set(allowed_queues)
    )
    job_labels = dict(job_labels or {})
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
    # Click spans of the actionable footer hints, refreshed by every draw.
    footer_spans = []

    def load(force=False):
        nonlocal last_scheduled
        with refresh_lock:
            if refresh["pending"]:
                return
            refresh["pending"] = True
            last_scheduled = time.time()

        def worker():
            try:
                queue_names = (
                    None
                    if allowed_queues is None
                    else allowed_queues | {getattr(cfg, "shared_queue", "shared")}
                )
                data = nodes.get_cluster_snapshot(
                    allocation_name,
                    force=force,
                    queue_names=queue_names
                )
            except Exception as exc:
                data = {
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
    restore_poll_mode(stdscr)
    load()

    def open_selected():
        """Open the details/actions modal for the selected row.

        Reads ``mode``/``rows`` at call time, so it always acts on the table
        the current loop iteration drew.
        """
        if not rows:
            return
        if mode == "nodes":
            _show_node_details(stdscr, rows[selected[mode]])
        else:
            _show_jupyter_menu(
                stdscr,
                rows[selected[mode]],
                on_action=lambda: load(force=True)
            )
        restore_poll_mode(stdscr)

    def draw_rows(rows, queue, pending):
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        draw_screen_header(stdscr, header)

        if snapshot is None:
            message = "Loading cluster data..." if pending else "No cluster data"
            safe_addstr(stdscr, STATUS_ROW, 1, message[: max(0, width - 2)], curses.color_pair(PAIR_INFO))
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
                filter_text += " · stale/error"
            safe_addstr(stdscr, STATUS_ROW, 0, filter_text[: max(0, width - 1)], curses.color_pair(PAIR_INFO))

        selected[mode] = min(selected[mode], max(0, len(rows) - 1))
        # (text, action) hint segments; actions are hit-tested on mouse
        # clicks and dispatched as the equivalent keypress (see HINT_KEYS).
        segments = [
            ("↑↓ select", None),
            ("Enter details", None),
            ("Tab/f filters", "filters"),
            ("</> GPU sort", None),
            ("/ search", "search"),
            ("r refresh", "refresh"),
            ("Ctrl+C quit", None),
        ]
        row = height - 1
        try:
            if mode == "nodes":
                _draw_nodes(stdscr, rows, selected[mode], TABLE_TOP, width, height)
            else:
                _draw_jupyter(stdscr, rows, selected[mode], TABLE_TOP, width, height)
            # Tabs panel in the bottom-left corner, matching the jobs screen.
            tabs_end = draw_tabs(stdscr, row, active=mode)
            hint_x = tabs_end + 2
            footer_spans[:] = []
            if hint_x < width - 1:
                footer_spans[:] = draw_hints(
                    stdscr,
                    row,
                    hint_x,
                    segments,
                    max(0, width - 1 - hint_x)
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
            if allowed_queues is not None:
                all_rows = [
                    row
                    for row in all_rows
                    if row.get("queue") in allowed_queues
                ]
            if mode == "nodes":
                prepared_rows = []
                for row in all_rows:
                    workloads = []
                    external_gpu = 0
                    for item in row["workloads"]:
                        if item["kind"] == "Job":
                            label = job_labels.get(item["task"])
                            if not label:
                                external_gpu += item["gpu"]
                                continue
                            item = dict(item)
                            item["display_task"] = (
                                f"{label} ({item['task']})"
                                if label != item["task"]
                                else item["task"]
                            )
                        workloads.append(item)
                    prepared_rows.append(
                        dict(
                            row,
                            workloads=workloads,
                            external_gpu=external_gpu
                        )
                    )
                all_rows = prepared_rows
            queues = ["ALL"] + sorted(
                {row["queue"] for row in all_rows if row.get("queue")}
            )
            queue_index[mode] %= len(queues)
            queue = queues[queue_index[mode]]
            if mode == "nodes":
                rows = _filter_nodes(
                    all_rows,
                    query[mode],
                    occupancy,
                    kind,
                    queue
                )
            else:
                rows = _filter_jupyter(
                    all_rows,
                    query[mode],
                    running_only,
                    queue
                )
            rows = _sort_rows(rows, mode, sort_gpu_desc)
        draw_rows(rows, queue, pending)

        key = stdscr.getch()
        if key == KEY_CTRL_C:
            return "quit"
        if key == KEY_ESC:
            return "jobs"
        dest = tab_for_number(key)
        if dest in ("jupyter", "nodes"):
            mode = dest
        elif dest:
            return dest
        elif key == curses.KEY_UP and selected[mode] > 0:
            selected[mode] -= 1
        elif key == curses.KEY_DOWN and selected[mode] < len(rows) - 1:
            selected[mode] += 1
        elif key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction < 0 and selected[mode] > 0:
                selected[mode] -= 1
            elif direction > 0 and selected[mode] < len(rows) - 1:
                selected[mode] += 1
            elif direction == 0 and event is not None and is_left_click(event[2]):
                click_x, click_y = event[0], event[1]
                height, width = stdscr.getmaxyx()
                if click_y == height - 1:
                    dest = tab_at(click_x, width)
                    if dest in ("jupyter", "nodes"):
                        mode = dest
                    elif dest:
                        return dest
                    else:
                        action = hint_at(footer_spans, click_x)
                        if action is not None:
                            curses.ungetch(HINT_KEYS[action])
                else:
                    index = _row_at(
                        click_y, selected[mode], len(rows), TABLE_TOP, height
                    )
                    if index is not None:
                        # Clicking the already-selected row opens it.
                        was_selected = index == selected[mode]
                        selected[mode] = index
                        if was_selected:
                            open_selected()
        elif key in (*KEY_ENTER_CHARS, curses.KEY_ENTER) and rows:
            open_selected()
        elif key == ord("<"):
            sort_gpu_desc = False
            selected[mode] = 0
        elif key == ord(">"):
            sort_gpu_desc = True
            selected[mode] = 0
        elif key == ord("/"):
            def apply_live_query(value, mode=mode, all_rows=all_rows, kind=kind,
                                 queue=queue, pending=pending, sort_gpu_desc=sort_gpu_desc):
                query[mode] = value
                if mode == "nodes":
                    live_rows = _filter_nodes(
                        all_rows,
                        value,
                        occupancy,
                        kind,
                        queue
                    )
                else:
                    live_rows = _filter_jupyter(
                        all_rows,
                        value,
                        running_only,
                        queue
                    )
                live_rows = _sort_rows(live_rows, mode, sort_gpu_desc)
                selected[mode] = 0
                draw_rows(live_rows, queue, pending)

            query[mode] = _read_query(
                stdscr,
                query[mode],
                on_change=apply_live_query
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

                def apply_nodes_filter(selection, queues=queues, mode=mode,
                                       all_rows=all_rows, pending=pending,
                                       sort_gpu_desc=sort_gpu_desc):
                    nonlocal occupancy, kind
                    occupancy = next(
                        (
                            value
                            for section, value in selection
                            if section == 0
                        ),
                        occupancy
                    )
                    kind = next(
                        (
                            value
                            for section, value in selection
                            if section == 1
                        ),
                        kind
                    )
                    queue_name = next(
                        (
                            value
                            for section, value in selection
                            if section == 2
                        ),
                        queues[queue_index[mode]]
                    )
                    queue_index[mode] = queues.index(queue_name)
                    selected[mode] = 0
                    live_rows = _filter_nodes(
                        all_rows,
                        query[mode],
                        occupancy,
                        kind,
                        queue_name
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
                    on_change=apply_nodes_filter
                )
                apply_nodes_filter(result)
            else:
                status_options = ["running", "all"]

                def apply_jupyter_filter(selection, queues=queues, mode=mode,
                                         all_rows=all_rows, pending=pending,
                                         sort_gpu_desc=sort_gpu_desc):
                    nonlocal running_only
                    status = next(
                        (
                            value
                            for section, value in selection
                            if section == 0
                        ),
                        "running" if running_only else "all"
                    )
                    running_only = status == "running"
                    queue_name = next(
                        (
                            value
                            for section, value in selection
                            if section == 1
                        ),
                        queues[queue_index[mode]]
                    )
                    queue_index[mode] = queues.index(queue_name)
                    selected[mode] = 0
                    live_rows = _filter_jupyter(
                        all_rows,
                        query[mode],
                        running_only,
                        queue_name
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
                    on_change=apply_jupyter_filter
                )
                apply_jupyter_filter(result)
            restore_poll_mode(stdscr)
            selected[mode] = 0
        elif key in (ord("t"), ord("T")) and mode == "nodes":
            kinds = ["ALL", "Job", "Jupyter"]
            kind = kinds[(kinds.index(kind) + 1) % len(kinds)]
            selected[mode] = 0
