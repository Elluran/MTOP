import curses
import json

from mtop.cloud.logs import get_job_logs
from mtop.get_nfs_logs import get_logs
from mtop.text_utils import wrap_text
from mtop.config import config as cfg


def normalize_logs(value):
    if isinstance(value, str):
        return value.splitlines() or [value]
    if isinstance(value, list):
        return [str(line) for line in value]
    return json.dumps(value, ensure_ascii=False, indent=2).splitlines()


def wrap_logs(lines, width):
    wrapped_logs = []
    for line in lines:
        if line.strip() == "":
            wrapped_logs.append("")
        else:
            wrapped_logs.extend(wrap_text(line, max(1, width - 2)))
    return wrapped_logs


def show_logs_screen(stdscr, job_name: str, search_nfs: bool = False):
    paths = get_logs(job_name=job_name) if search_nfs else []
    logs_idx = 0

    def load_nfs(idx):
        if not paths:
            return ["No logs were found on NFS for this job"], "None"
        try:
            with open(paths[idx], "r") as file:
                return file.read().splitlines(), paths[idx]
        except OSError as exc:
            return [f"Failed to read log: {exc}"], paths[idx]

    if search_nfs:
        logs_content, logs_path = load_nfs(0)
    else:
        logs_path = ""
        try:
            logs_content = normalize_logs(
                get_job_logs(
                    job_name,
                    cfg.workspace_api_key,
                    cfg.workspace_id,
                    cfg.region,
                )
            )
        except RuntimeError as exc:
            logs_content = [str(exc)]

    scroll_pos = 0
    stdscr.keypad(True)
    stdscr.nodelay(False)
    stdscr.timeout(-1)

    wrapped_logs = []
    wrapped_width = None

    while True:
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        visible_lines = max(1, height - 4)
        if wrapped_width != width:
            wrapped_logs = wrap_logs(logs_content, width)
            wrapped_width = width
        max_scroll = max(0, len(wrapped_logs) - visible_lines)
        scroll_pos = min(scroll_pos, max_scroll)
        header = "Job Logs · ↑↓ PgUp/PgDn Home/End · ←→ file · Esc close"
        try:
            stdscr.addstr(
                0,
                0,
                header[: max(0, width - 1)],
                curses.color_pair(3) | curses.A_BOLD,
            )
            if height > 1:
                stdscr.addstr(1, 0, "─" * max(0, width - 1), curses.color_pair(3))
        except curses.error:
            pass

        for i in range(visible_lines):
            line_idx = scroll_pos + i
            if line_idx < len(wrapped_logs):
                line = wrapped_logs[line_idx]
                if 2 + i < height - 1:
                    try:
                        stdscr.addstr(
                            2 + i,
                            1,
                            line[: max(0, width - 2)],
                            curses.color_pair(2),
                        )
                    except curses.error:
                        pass

        footer = (
            f"{scroll_pos + 1}-{min(scroll_pos + visible_lines, len(wrapped_logs))}"
            f"/{len(wrapped_logs)}"
        )
        if search_nfs:
            footer += f" · {logs_path}"
        try:
            stdscr.addstr(
                height - 1,
                1,
                footer[: max(0, width - 2)],
                curses.color_pair(6),
            )
        except curses.error:
            pass
        stdscr.refresh()

        key = stdscr.getch()

        if key == 27:
            break
        elif key == curses.KEY_UP and scroll_pos > 0:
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
        elif search_nfs and key == curses.KEY_RIGHT:
            logs_idx = min(len(paths) - 1, logs_idx + 1) if paths else 0
            logs_content, logs_path = load_nfs(logs_idx)
            scroll_pos = 0
            wrapped_width = None
        elif search_nfs and key == curses.KEY_LEFT:
            logs_idx = max(0, logs_idx - 1)
            logs_content, logs_path = load_nfs(logs_idx)
            scroll_pos = 0
            wrapped_width = None

    stdscr.erase()
    stdscr.nodelay(False)
    stdscr.timeout(200)
