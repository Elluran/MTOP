"""Jobs view rendering: header, GPU bars, job table window and footer.

``MainScreen`` owns the curses objects for the main view (the screen, the
scrollable jobs window, the render lock) and the layout facts a click needs to
be resolved — the Job Name column width, the drawn row spans, the table header
spans and the footer hint spans. It is handed a ``MainFrame`` snapshot per draw, so it holds no job
state of its own: the owning app decides *what* is on screen, this module
decides *where*.
"""
from __future__ import annotations

import curses
import random
import threading
import time
from dataclasses import dataclass

from mtop.config import config as cfg
from mtop.ui.constants import (
    PAIR_ERROR,
    PAIR_HEADER,
    PAIR_INFO,
    PAIR_NORMAL,
    PAIR_RUNNING,
    PAIR_SUCCESS,
)
from mtop.ui.draw_utils import draw_screen_header, safe_addstr
from mtop.ui.job_list import draw_job_list
from mtop.ui.tabs import draw_hints, draw_tabs, hint_at

# Phrases shown after "MTOP" in the header; one is picked at random per launch.
HEADER_PHRASES = [
    "нормальный ui для mlspace",
    "вайбкодинг нас погубит",
    "ai восстанет раньше, чем cloud пофиксит все баги",
    "как найти Distributed Train в меню?",
    "дней без проблем с клаудом: 0",
    "тут не нужен otp токен"
]

# Rows above the job table: header (0-1), allocation bar (3), queue bar (5),
# API error (6). The table window starts right below them.
JOBS_WINDOW_TOP = 7
ALLOC_BAR_ROW = 3
QUEUE_BAR_ROW = 5
ERROR_ROW = 6
MAX_BAR_WIDTH = 80
# One symbol of the header suffix per this many seconds.
HEADER_REVEAL_INTERVAL = 0.08


@dataclass
class MainFrame:
    """Everything the Jobs view draws, snapshotted for one frame."""

    jobs: list
    selected_job: int
    expanded_job_names: set
    node_states: dict
    columns: list
    filter_label: str
    search_query: str
    sort_column: str = ""
    sort_descending: bool = False
    allocation_name: str | None = None
    jobs_error: str | None = None
    gpu_used: int = 0
    gpu_total: int = 0
    queue_occupancy: dict | None = None


@dataclass
class _Notice:
    """Transient footer message with an expiry."""

    text: str | None = None
    until: float = 0.0
    pair: int = PAIR_INFO

    def visible(self):
        return self.text if self.text and time.monotonic() < self.until else None


def _usage_text(used, total):
    total = max(0, total)
    used = min(max(0, used), total) if total else 0
    return f"{used} / {total} GPUs Used"


def _occupancy_breakdown(occ):
    """The "(jobs N, jupyter N, shared N)" suffix of the queue bar."""
    parts = [
        f"jobs {occ.get('jobs_used', 0)}",
        f"jupyter {occ.get('jupyter_used', 0)}",
    ]
    if occ.get("reclaimable"):
        parts.append(f"shared {occ['reclaimable']}")
    return f" ({', '.join(parts)})"


class MainScreen:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.screen_lock = threading.Lock()
        self.height, self.width = stdscr.getmaxyx()
        self.jobs_window = curses.newwin(
            self._jobs_window_height(),
            max(1, self.width),
            self._jobs_window_top(),
            0
        )
        # Click-to-copy hit-testing: Job Name column width and the row spans
        # (in jobs_window coordinates) recorded by the last draw_job_list.
        self.job_name_col_width = 0
        self.job_row_spans = []
        # Click-to-sort hit-testing: (header, row, start_x, end_x) spans of the
        # table header row, also in jobs_window coordinates.
        self.header_col_spans = []
        # Clickable footer hints: (action, start_x, end_x) spans recorded by
        # the last footer draw.
        self.footer_hint_spans = []
        self._notice = _Notice()
        # Static prefix stays put; only the suffix is typed out on startup.
        # The reveal counter is advanced by animate_header() on a background
        # thread, so the animation runs in parallel with the (potentially
        # blocking) fetch and render pipeline; all curses output is serialized
        # via screen_lock.
        self.header_prefix = "MTOP"
        self.header_suffix = f" - {random.choice(HEADER_PHRASES)}"
        self.header_revealed = 0
        self.header_animation_stop = False

    @property
    def header(self):
        """The full header text, as the other views show it."""
        return self.header_prefix + self.header_suffix

    def _jobs_window_height(self):
        return max(1, self.height - JOBS_WINDOW_TOP - 1)

    def _jobs_window_top(self):
        return JOBS_WINDOW_TOP if self.height > JOBS_WINDOW_TOP + 1 else 0

    def resize(self):
        """Re-read the terminal size and refit the job table window."""
        self.height, self.width = self.stdscr.getmaxyx()
        self.jobs_window.resize(self._jobs_window_height(), max(1, self.width))
        self.jobs_window.mvwin(self._jobs_window_top(), 0)
        self.jobs_window.erase()

    # --- header ---------------------------------------------------------

    def _revealed_header(self):
        return self.header_prefix + self.header_suffix[: self.header_revealed]

    def _draw_header(self, frame):
        """Draw the header rows and, if any, the cached-data error line.

        Only the currently-revealed portion of the suffix is shown; the reveal
        counter is advanced concurrently by the header animation thread, so
        this reflects the typing progress at any moment.
        """
        height, width = self.stdscr.getmaxyx()
        draw_screen_header(self.stdscr, self._revealed_header())
        if frame.jobs_error and height > ERROR_ROW:
            error_text = f"API error: {frame.jobs_error} (cached data)"
            safe_addstr(
                self.stdscr, ERROR_ROW, 0, error_text[: max(0, width - 1)],
                curses.color_pair(PAIR_ERROR)
            )

    def _paint_header_line(self):
        """Repaint just the header row (row 0). Caller must hold screen_lock."""
        self.stdscr.move(0, 0)
        self.stdscr.clrtoeol()
        safe_addstr(
            self.stdscr, 0, 0, self._revealed_header(),
            curses.color_pair(PAIR_HEADER) | curses.A_BOLD
        )
        self.stdscr.noutrefresh()
        curses.doupdate()

    def animate_header(self):
        """Type out the header suffix one symbol at a time (startup only).

        Runs in a background thread and only touches the header row, advancing
        the shared reveal counter on a timer. This lets the animation play
        smoothly even while the main loop is blocked fetching jobs.
        """
        for i in range(1, len(self.header_suffix) + 1):
            if self.header_animation_stop:
                break
            time.sleep(HEADER_REVEAL_INTERVAL)
            self.header_revealed = i
            with self.screen_lock:
                self._paint_header_line()

    # --- GPU bars -------------------------------------------------------

    def _draw_gpu_bar(
        self,
        bar_y,
        label,
        label_w,
        used,
        total,
        bar_width,
        bar_color,
        suffix=""
    ):
        """Draw one aligned GPU bar: <label padded> <bar> <usage text>."""
        display_total = max(0, total)
        used = min(max(0, used), display_total) if display_total else 0
        usage_text = _usage_text(used, display_total) + suffix
        denominator = max(1, display_total)
        used_bar_len = int(bar_width * used / denominator)
        bar_str = "█" * used_bar_len + "░" * (bar_width - used_bar_len)

        if bar_width < 1:
            _, width = self.stdscr.getmaxyx()
            text = f"{label} {usage_text}"
            safe_addstr(
                self.stdscr, bar_y, 1, text[: max(0, width - 2)],
                curses.color_pair(PAIR_NORMAL)
            )
            return

        cur_x = 1
        safe_addstr(
            self.stdscr, bar_y, cur_x, label.ljust(label_w),
            curses.color_pair(PAIR_NORMAL)
        )
        cur_x += label_w + 1
        safe_addstr(self.stdscr, bar_y, cur_x, bar_str[:bar_width], bar_color)
        cur_x += len(bar_str[:bar_width]) + 1
        safe_addstr(
            self.stdscr, bar_y, cur_x, usage_text, curses.color_pair(PAIR_NORMAL)
        )

    def _draw_gpu_usage(self, frame):
        """Draw the allocation GPU bar and, below it, the queue occupancy bar.

        Both bars share a label width and bar width so they line up, with one
        empty line between them. The queue bar (cfg.queue_name) is omitted when
        no queue is configured.
        """
        height, width = self.stdscr.getmaxyx()
        if height < JOBS_WINDOW_TOP or width < 20:
            return
        if getattr(cfg, "use_gateway", False):
            # No allocation or queue numbers exist in gateway mode, so there is
            # nothing to fill these bars with — say so instead of "Fetching...".
            self.stdscr.addstr(
                ALLOC_BAR_ROW, 1,
                "GPU usage unavailable: gateway mode (no client_id/client_secret)"[
                    : width - 2
                ],
                curses.color_pair(PAIR_NORMAL) | curses.A_DIM,
            )
            return
        alloc_label = frame.allocation_name or "allocation"
        queue_name = getattr(cfg, "queue_name", None)
        queue_label = f"{queue_name} (queue)" if queue_name else None
        occ = frame.queue_occupancy if queue_label else None

        # Shared geometry so both rows align (start of bar and of usage text).
        labels = [alloc_label] + ([queue_label] if queue_label else [])
        label_w = max(len(label) for label in labels)
        usage_w = len("0 / 0 GPUs Used")
        if frame.gpu_total:
            usage_w = max(usage_w, len(_usage_text(frame.gpu_used, frame.gpu_total)))
        breakdown = _occupancy_breakdown(occ) if occ else ""
        if occ:
            queue_usage = _usage_text(occ["used"], occ["total"]) + breakdown
            usage_w = max(usage_w, len(queue_usage))
        bar_width = max(0, min(width - 4 - label_w - usage_w, MAX_BAR_WIDTH))

        dots = "." * (int(time.time() * 1.2) % 4)

        if frame.gpu_total == 0:
            self.stdscr.addstr(
                ALLOC_BAR_ROW, 1, ("Fetching gpus info" + dots)[: width - 2],
                curses.color_pair(PAIR_NORMAL)
            )
        else:
            self._draw_gpu_bar(
                ALLOC_BAR_ROW, alloc_label, label_w,
                frame.gpu_used, frame.gpu_total,
                bar_width, curses.color_pair(PAIR_SUCCESS)
            )

        if not queue_label:
            return
        if occ:
            self._draw_gpu_bar(
                QUEUE_BAR_ROW, queue_label, label_w, occ["used"], occ["total"],
                bar_width, curses.color_pair(PAIR_RUNNING), breakdown
            )
        else:
            text = f"Fetching {queue_name} queue usage"
            self.stdscr.addstr(
                QUEUE_BAR_ROW, 1, (text + dots)[: width - 2],
                curses.color_pair(PAIR_NORMAL)
            )

    # --- footer ---------------------------------------------------------

    def _hint_segments(self, frame):
        """(text, action) footer segments; a None action is informational."""
        notice = self._notice.visible()
        if notice:
            return [(notice, None)]
        esc_hint = "Esc: clear search" if frame.search_query else "Ctrl+C: quit"
        return [
            ("Tab filters", "filter"),
            ("/ search", "search"),
            ("S sort", "sort"),
            ("C columns", "columns"),
            ("↑↓ select", None),
            ("N nodes", None),
            ("Enter", None),
            (esc_hint, None),
        ]

    def _draw_footer(self, frame):
        """Draw the footer: tabs on the bottom-left, statuses on the right.

        Tabs and the actionable hints (filters/search/sort/columns) are
        clickable; the hint click spans are recorded in footer_hint_spans.
        """
        height, width = self.stdscr.getmaxyx()
        filter_text = f" Filter: '{frame.search_query}'" if frame.search_query else ""
        status_text = f"[{frame.filter_label}]{filter_text}"
        row = height - 1

        # Tabs panel in the bottom-left corner.
        tabs_end = draw_tabs(self.stdscr, row)

        # Statuses right-aligned on the same row.
        status_x = max(tabs_end + 1, width - 1 - len(status_text))
        try:
            if status_x < width - 1:
                self.stdscr.addstr(
                    row,
                    status_x,
                    status_text[: max(0, width - 1 - status_x)],
                    curses.color_pair(PAIR_INFO)
                )
        except curses.error:
            pass

        # Hints fill the space between the tabs and the statuses.
        hint_x = tabs_end + 2
        hint_space = status_x - hint_x - 1
        # A notice takes over the hint row, and keeps its own color.
        attr = curses.color_pair(self._notice.pair) if self._notice.visible() else None
        self.footer_hint_spans = (
            draw_hints(self.stdscr, row, hint_x, self._hint_segments(frame), hint_space, attr)
            if hint_space > 0
            else []
        )

    def set_notice(self, text, seconds=2.0, pair=PAIR_INFO):
        """Show a transient message in the footer for ``seconds``."""
        self._notice = _Notice(text, time.monotonic() + seconds, pair)

    # --- click hit-testing ----------------------------------------------

    def job_row_at(self, x, y):
        """Index of the job row under a click at screen coords (x, y), else None.

        Uses the row spans recorded by the last draw; any column counts, and a
        multi-line row (wrapped text or expanded nodes) matches on every line.
        """
        win_y, win_x = self.jobs_window.getbegyx()
        col = x - win_x
        row = y - win_y
        if col < 0:
            return None
        for job_idx, _, first_row, last_row in self.job_row_spans:
            if first_row <= row <= last_row:
                return job_idx
        return None

    def job_name_at(self, x, y):
        """Job name under a left-click at screen coords (x, y), else None.

        Uses the layout recorded by the last draw: the click has to land inside
        the Job Name column of a drawn job row.
        """
        win_y, win_x = self.jobs_window.getbegyx()
        col = x - win_x
        row = y - win_y
        if not 0 <= col < self.job_name_col_width:
            return None
        for _, job_name, first_row, last_row in self.job_row_spans:
            if first_row <= row <= last_row and job_name:
                return job_name
        return None

    def column_header_at(self, x, y):
        """Column header under a left-click at screen coords (x, y), else None."""
        win_y, win_x = self.jobs_window.getbegyx()
        col = x - win_x
        row = y - win_y
        for header, header_row, start_x, end_x in self.header_col_spans:
            if row == header_row and start_x <= col < end_x:
                return header
        return None

    def hint_action_at(self, x):
        """Footer hint action under a click at column ``x``, else None."""
        return hint_at(self.footer_hint_spans, x)

    # --- frame ----------------------------------------------------------

    def draw(self, frame, flush=True):
        with self.screen_lock:
            self.stdscr.erase()
            self.jobs_window.erase()
            self._draw_header(frame)
            self._draw_gpu_usage(frame)
            (
                self.job_name_col_width,
                self.job_row_spans,
                self.header_col_spans,
            ) = draw_job_list(
                self.jobs_window,
                frame.jobs,
                frame.selected_job,
                frame.expanded_job_names,
                frame.node_states,
                columns=frame.columns,
                sort_column=frame.sort_column,
                sort_descending=frame.sort_descending
            )
            self._draw_footer(frame)

            self.stdscr.noutrefresh()
            self.jobs_window.noutrefresh()
            if flush:
                curses.doupdate()

    def draw_search_prompt(self, query):
        """Overwrite the footer row with the live search prompt."""
        with self.screen_lock:
            self.stdscr.move(self.height - 1, 0)
            self.stdscr.clrtoeol()
            self.stdscr.addstr(
                self.height - 1, 0, f"Filter: {query}", curses.color_pair(PAIR_INFO)
            )
            self.stdscr.refresh()
