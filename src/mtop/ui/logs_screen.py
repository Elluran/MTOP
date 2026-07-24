import curses
import json

from mtop.cloud.logs import get_job_logs
from mtop.get_nfs_logs import get_logs
from mtop.text_utils import wrap_text
from mtop.ui.mouse import disable_mouse, enable_mouse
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


class LogPager:
    """Lazily wraps log lines so large logs don't block the UI.

    Only lines that are actually rendered get wrapped, and results are
    cached per width. Scroll position is tracked as a (line, fragment)
    cursor into the original lines instead of a flat wrapped-line index,
    which avoids wrapping the whole log up front.
    """

    def __init__(self, lines):
        self.lines = lines or [""]
        self.width = None
        self._cache = {}

    def set_width(self, width):
        if width != self.width:
            self.width = width
            self._cache.clear()

    def wrap_line(self, idx):
        frags = self._cache.get(idx)
        if frags is None:
            line = self.lines[idx]
            if line.strip() == "":
                frags = [""]
            else:
                frags = wrap_text(line, max(1, (self.width or 1) - 2)) or [""]
            self._cache[idx] = frags
        return frags

    def advance(self, cursor, rows):
        """Move the cursor forward by ``rows`` display rows (clamped to end)."""
        line_idx, frag_idx = cursor
        for _ in range(rows):
            if frag_idx + 1 < len(self.wrap_line(line_idx)):
                frag_idx += 1
            elif line_idx + 1 < len(self.lines):
                line_idx += 1
                frag_idx = 0
            else:
                break
        return line_idx, frag_idx

    def rewind(self, cursor, rows):
        """Move the cursor backward by ``rows`` display rows (clamped to top)."""
        line_idx, frag_idx = cursor
        for _ in range(rows):
            if frag_idx > 0:
                frag_idx -= 1
            elif line_idx > 0:
                line_idx -= 1
                frag_idx = len(self.wrap_line(line_idx)) - 1
            else:
                break
        return line_idx, frag_idx

    def bottom_cursor(self):
        last = len(self.lines) - 1
        return last, len(self.wrap_line(last)) - 1

    def max_top(self, visible_lines):
        """Top cursor such that the last row sits at the bottom of the view."""
        return self.rewind(self.bottom_cursor(), visible_lines - 1)

    def clamp(self, cursor, visible_lines):
        max_top = self.max_top(visible_lines)
        return min(cursor, max_top)

    def rows_from(self, cursor, count):
        """Return up to ``count`` (line_idx, text) rows starting at ``cursor``."""
        line_idx, frag_idx = cursor
        rows = []
        while len(rows) < count and line_idx < len(self.lines):
            frags = self.wrap_line(line_idx)
            while frag_idx < len(frags) and len(rows) < count:
                rows.append((line_idx, frags[frag_idx]))
                frag_idx += 1
            line_idx += 1
            frag_idx = 0
        return rows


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

    pager = LogPager(logs_content)
    top = (0, 0)
    stdscr.keypad(True)
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    # Release the mouse so log text can be selected/copied natively.
    disable_mouse()

    try:
        while True:
            stdscr.erase()
            height, width = stdscr.getmaxyx()
            visible_lines = max(1, height - 4)
            pager.set_width(width)
            top = pager.clamp(top, visible_lines)
            rows = pager.rows_from(top, visible_lines)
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

            for i, (_, line) in enumerate(rows):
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

            first_line = rows[0][0] if rows else top[0]
            last_line = rows[-1][0] if rows else top[0]
            footer = f"{first_line + 1}-{last_line + 1}/{len(pager.lines)} lines"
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
            elif key == curses.KEY_UP:
                top = pager.rewind(top, 1)
            elif key == curses.KEY_DOWN:
                top = pager.advance(top, 1)
            elif key == curses.KEY_PPAGE:
                top = pager.rewind(top, visible_lines)
            elif key == curses.KEY_NPAGE:
                top = pager.advance(top, visible_lines)
            elif key == curses.KEY_HOME:
                top = (0, 0)
            elif key == curses.KEY_END:
                top = pager.max_top(visible_lines)
            elif search_nfs and key == curses.KEY_RIGHT:
                logs_idx = min(len(paths) - 1, logs_idx + 1) if paths else 0
                logs_content, logs_path = load_nfs(logs_idx)
                pager = LogPager(logs_content)
                top = (0, 0)
            elif search_nfs and key == curses.KEY_LEFT:
                logs_idx = max(0, logs_idx - 1)
                logs_content, logs_path = load_nfs(logs_idx)
                pager = LogPager(logs_content)
                top = (0, 0)
    finally:
        enable_mouse()
        stdscr.erase()
        stdscr.nodelay(False)
        stdscr.timeout(200)
