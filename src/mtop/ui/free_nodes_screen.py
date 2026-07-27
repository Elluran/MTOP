"""Scrollable free-nodes report (the Queue tab).

Shows the same overview as ``allocation_monitoring/free_nodes_report.py`` for
the configured queue: allocation, queue, node count, GPUs available (with
shared eviction) and, per node grouped by occupancy, the tasks running on it.

The node data is fetched exactly once, when the tab is opened.
"""
from __future__ import annotations

import curses
import threading
from collections import defaultdict

import requests

from mtop.cloud import nodes
from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction
from mtop.ui.tabs import draw_tabs, tab_at, tab_for_number


def _kind(pod: dict) -> str:
    return " (Jupyter Server)" if pod.get("is_notebook") else ""


def _build_report_lines(data: dict, job_labels=None) -> list[tuple[str, int]]:
    """Turn a collect() result into (text, color_pair) lines for rendering.

    ``job_labels`` maps job name -> description (as in the Nodes view); when
    a pod's task has a description it is shown right after the task name.
    """
    gpn = data["gpu_per_node"]
    rows = data["rows"]

    by_used: dict[int, list] = defaultdict(list)
    for row in rows:
        by_used[row["own_used"]].append(row)

    full_free = by_used.get(0, [])
    free_gpu_total = sum(row["free_after_evict"] for row in rows)
    own_busy_gpu = sum(row["own_used"] for row in rows)

    # Width of the user column across every pod shown, so task names line up.
    # Only notebook pods carry a user; jobs don't display one.
    displayed_pods = []
    for row in rows:
        displayed_pods.extend(row["own_pods"])
        displayed_pods.extend(p for p in row["shared_pods"] if not p.get("foreign"))
    user_w = max(
        (len(_pod_user(p)) for p in displayed_pods if p.get("is_notebook")),
        default=0,
    )

    head = curses.color_pair(3)
    info = curses.color_pair(6)
    normal = curses.color_pair(2)
    dim = curses.color_pair(2) | curses.A_DIM
    green = curses.color_pair(4)

    lines: list[tuple[str, int]] = []
    lines.append((f"Allocation: {data['allocation']}", head))
    lines.append((f"Queue: {data['queue']}", head))
    lines.append(
        (
            f"Nodes in queue: {data['node_count']}  "
            f"({data['node_count'] * gpn} GPU total)",
            head,
        )
    )
    lines.append(("", normal))
    lines.append(
        (
            f"► GPUs available total (with shared eviction): {free_gpu_total} GPU",
            info,
        )
    )
    lines.append((f"► Currently in use by queue {data['queue']}: {own_busy_gpu} GPU", info))
    lines.append(("", normal))

    lines.append(
        (
            f"[0/{gpn}] {gpn} GPU free — {len(full_free)} node(s):",
            head,
        )
    )
    for row in full_free:
        lines.append((f"   {row['node']}", normal))
    lines.append(("", normal))

    for used in range(1, gpn + 1):
        group = by_used.get(used, [])
        if not group:
            continue
        free = gpn - used
        lines.append(
            (
                f"[{used}/{gpn}] {free} GPU free — {len(group)} node(s):",
                head,
            )
        )
        for row in group:
            lines.append((f"   {row['node']}", normal))
            for pod in row["own_pods"]:
                lines.append((_fmt_pod(pod, user_w, _pod_desc(pod, job_labels)), dim))
            # Only our own shared pods; foreign ones get evicted anyway.
            for pod in row["shared_pods"]:
                if not pod.get("foreign"):
                    lines.append((_fmt_pod(pod, user_w, _pod_desc(pod, job_labels)), dim))
        lines.append(("", normal))

    return lines


def _pod_desc(pod: dict, job_labels) -> str:
    """Description for a pod's task, or "" when unknown/same as the name."""
    if not job_labels:
        return ""
    task = pod.get("task")
    desc = job_labels.get(task)
    return desc if desc and desc != task else ""


def _pod_user(pod: dict) -> str:
    return str(pod.get("user") or "")


def _fmt_pod(pod: dict, user_w: int = 0, desc: str = "") -> str:
    suffix = f"  {desc}" if desc else ""
    user = _pod_user(pod)
    user_col = f"{user.ljust(user_w)}  " if user or user_w else ""
    return (
        f"      {pod['gpu']} GPU  {user_col}"
        f"{pod.get('task')}{_kind(pod)}{suffix}"
    )


def _fetch_report_lines(queue_name, shared_queue_name, allocation_name, job_labels=None):
    """Fetch node data once and return (lines, ok)."""
    err = curses.color_pair(5)
    try:
        data = nodes.collect_free_nodes_report(
            queue_name,
            shared_queue_name=shared_queue_name,
            allocation_name=allocation_name,
        )
    except requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else None
        if code == 429:
            return (
                [
                    ("Rate limit hit on /allocations/{id}/nodes.", err),
                    ("", curses.color_pair(2)),
                    (
                        "This endpoint has a workspace-wide daily quota "
                        "(10000/day).",
                        curses.color_pair(2),
                    ),
                    (
                        "Try again later, or reduce other pollers hitting "
                        "/nodes.",
                        curses.color_pair(2),
                    ),
                ],
                False,
            )
        return ([(f"Failed to load node report: HTTP {code}", err)], False)
    except requests.exceptions.RequestException as exc:
        return ([(f"Failed to load node report: {exc}", err)], False)

    return (_build_report_lines(data, job_labels), True)


def show_free_nodes_screen(
    stdscr,
    queue_name: str | None,
    shared_queue_name: str = "shared",
    allocation_name: str | None = None,
    job_labels=None,
):
    """Show the scrollable free-nodes report for ``queue_name``.

    ``job_labels`` maps job name -> description, shown right after the task
    name. Returns the key of the tab to switch to ("jobs", "jupyter",
    "nodes", "settings") or "quit".
    """
    report_lines: list[tuple[str, int]] | None = None
    refresh_lock = threading.Lock()
    result_holder: dict[str, list[tuple[str, int]] | None] = {"lines": None}

    if not queue_name:
        report_lines = [
            (
                "No queue configured. Set 'queue_name' in config.toml.",
                curses.color_pair(5),
            )
        ]
    else:
        def worker():
            try:
                lines, _ = _fetch_report_lines(
                    queue_name, shared_queue_name, allocation_name, job_labels
                )
            except Exception as exc:
                err = curses.color_pair(5)
                lines = [(f"Failed to load node report: {exc}", err)]
            with refresh_lock:
                result_holder["lines"] = lines

        threading.Thread(target=worker, daemon=True).start()

    stdscr.keypad(True)
    stdscr.nodelay(False)
    stdscr.timeout(200)
    scroll_pos = 0

    while True:
        with refresh_lock:
            if result_holder["lines"] is not None:
                report_lines = result_holder["lines"]
                result_holder["lines"] = None

        height, width = stdscr.getmaxyx()
        stdscr.erase()

        if report_lines is None:
            loading = f"Loading node report for queue '{queue_name}'..."
            try:
                stdscr.addstr(
                    0, 0, loading[: width - 1], curses.color_pair(3) | curses.A_BOLD
                )
            except curses.error:
                pass
            row = height - 1
            draw_tabs(stdscr, row, active="queue")
        else:
            visible_lines = height - 3
            max_scroll = max(0, len(report_lines) - visible_lines)
            scroll_pos = min(scroll_pos, max_scroll)

            header = "Free Nodes Report - ↑↓ scroll, PgUp/PgDn page, Home/End top/bottom"
            try:
                stdscr.addstr(0, 0, header[: width - 1], curses.color_pair(3) | curses.A_BOLD)
                stdscr.addstr(1, 0, "─" * (width - 1), curses.color_pair(3))
            except curses.error:
                pass

            for i in range(visible_lines):
                line_idx = scroll_pos + i
                if line_idx >= len(report_lines):
                    break
                text, attr = report_lines[line_idx]
                if 2 + i < height - 1:
                    try:
                        stdscr.addstr(2 + i, 1, text[: width - 2], attr)
                    except curses.error:
                        pass

            # Tabs panel in the bottom-left corner, matching the other views.
            row = height - 1
            tabs_end = draw_tabs(stdscr, row, active="queue")
            footer = (
                f"Line {scroll_pos + 1}-"
                f"{min(scroll_pos + visible_lines, len(report_lines))} "
                f"of {len(report_lines)}"
            )
            footer_x = tabs_end + 2
            if footer_x < width - 1:
                try:
                    stdscr.addstr(
                        row,
                        footer_x,
                        footer[: max(0, width - 1 - footer_x)],
                        curses.color_pair(6),
                    )
                except curses.error:
                    pass

        stdscr.refresh()
        key = stdscr.getch()

        if key == -1:
            continue

        if key == 3:  # Ctrl+C
            destination = "quit"
            break
        if key == 27:
            destination = "jobs"
            break
        dest = tab_for_number(key)
        if dest and dest != "queue":
            destination = dest
            break

        if key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction == 0 and event is not None and is_left_click(event[2]):
                click_x, click_y = event[0], event[1]
                if click_y == height - 1:
                    dest = tab_at(click_x, width)
                    if dest and dest != "queue":
                        destination = dest
                        break
            elif report_lines is not None:
                max_scroll = max(0, len(report_lines) - (height - 3))
                if direction < 0:
                    scroll_pos = max(0, scroll_pos - 3)
                elif direction > 0:
                    scroll_pos = min(max_scroll, scroll_pos + 3)
        elif report_lines is not None:
            visible_lines = height - 3
            max_scroll = max(0, len(report_lines) - visible_lines)
            if key == curses.KEY_UP and scroll_pos > 0:
                scroll_pos -= 1
            elif key == curses.KEY_DOWN and scroll_pos < max_scroll:
                scroll_pos += 1
            elif key == curses.KEY_PPAGE:
                scroll_pos = max(0, scroll_pos - visible_lines)
            elif key == curses.KEY_NPAGE:
                scroll_pos = min(max_scroll, scroll_pos + visible_lines)
            elif key == curses.KEY_HOME:
                scroll_pos = 0
            elif key == curses.KEY_END:
                scroll_pos = max_scroll

    stdscr.erase()
    stdscr.timeout(200)
    return destination
