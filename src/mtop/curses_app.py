#!/usr/bin/env python3

import curses
import os
import random
import signal
import sys
import threading
import time
import logging

from mtop.cloud import allocations
from mtop.cloud import nodes
from mtop.cloud.jobs import list_jobs, JOB_STATUSES, jobs_from_list_response
from mtop.cloud.monitoring import (
    apply_display_status,
    get_job_gpu_utilization,
    is_gpu_util_loading,
    reset_project_id_cache,
)

from .config import CREDS_MISSING_MSG, config as cfg
from mtop.utils import reset_cached
from mtop.ui.job_list import draw_job_list
from mtop.ui.notifications import show_notification
from mtop.ui.action_menu import show_action_menu
from mtop.ui.status_filter_menu import show_filter_menu
from mtop.ui.workspace_menu import show_workspace_menu
from mtop.ui.free_nodes_screen import show_free_nodes_screen

logging.basicConfig(filename="debug.log", level=logging.INFO)

# Selectable workspaces (API ``region``) offered on first launch when none is
# configured yet; the choice is persisted to config.toml as ``region``.
WORKSPACES = ["DGX2-MT", "A100-MT", "SR003", "SR004", "SR005", "SR006", "SR008"]


def setup_colors():
    """Initialize the shared color pairs used across the UI."""
    curses.start_color()
    curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_BLUE)  # Selected row
    curses.init_pair(2, curses.COLOR_WHITE, curses.COLOR_BLACK)  # Normal text
    curses.init_pair(3, curses.COLOR_YELLOW, curses.COLOR_BLACK)  # Headers
    curses.init_pair(4, curses.COLOR_GREEN, curses.COLOR_BLACK)  # Status
    curses.init_pair(5, curses.COLOR_RED, curses.COLOR_BLACK)  # Error/Warning
    curses.init_pair(6, curses.COLOR_CYAN, curses.COLOR_BLACK)  # Info
    curses.init_pair(7, curses.COLOR_BLUE, curses.COLOR_BLACK)  # Running

# Phrases shown after "MTOP" in the header; one is picked at random per launch.
HEADER_PHRASES = [
    "нормальный ui для mlspace", 
    "вайбкодинг нас погубит",
    "ai восстанет раньше, чем cloud пофиксит все баги",
    "как найти Distributed Train в меню?",
    "дней без проблем с клаудом: 0",
    "тут не нужен otp токен"
]


class JobMonitor:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.selected_job = 0
        self.prev_selected = -1
        self.scroll_offset = 0
        setup_colors()
        self.setup_signal_handlers()
        self.search_query = ""
        self.status_options = [s for s in JOB_STATUSES if s != "ALL"]
        self.selected_statuses = self.load_selected_statuses()
        # Queues are discovered from live job data; we persist the queues the
        # user has hidden so new queues are shown by default.
        self.hidden_queues = set(getattr(cfg, "hidden_queues", None) or [])
        self.known_queues = []
        # Resolved lazily from the allocations API (see current_allocation_name);
        # shown on the GPU usage bar and selectable in the filter menu.
        self.allocation_name = None
        self.all_jobs_data = []
        self.jobs_error = None
        # Occupancy of the configured queue (cfg.queue_name) on its own nodes;
        # refreshed from the rate-limited /nodes endpoint in the background.
        self.queue_occupancy = None
        self.height, self.width = stdscr.getmaxyx()
        self.jobs_window = curses.newwin(self.height - 8, self.width, 7, 0)
        # Static prefix stays put; only the suffix is typed out on startup.
        # The reveal counter is advanced by a background thread so the typing
        # animation runs in parallel with the (potentially blocking) job fetch
        # and render pipeline. All curses output is serialized via screen_lock.
        self.header_prefix = "MTOP"
        self.header_suffix = f" - {random.choice(HEADER_PHRASES)}"
        self.header_revealed = 0
        self.screen_lock = threading.Lock()

    def resize_jobs_window(self):
        self.jobs_window.resize(max(0, self.height - 8), self.width)
        self.jobs_window.mvwin(7, 0)
        self.jobs_window.erase()

    def apply_filter(self, jobs, query):
        """Filter jobs based on search query."""
        if not query:
            return jobs

        query = query.lower()
        filtered = []
        for job in jobs:
            # Check relevant fields
            name = str(job.get("job_name", "")).lower()
            desc = str(job.get("job_desc", "")).lower()
            status = str(job.get("display_status", job.get("status", ""))).lower()
            instance = str(job.get("instance_type", "")).lower()

            if (
                query in name
                or query in desc
                or query in status
                or query in instance
            ):
                filtered.append(job)
        return filtered

    def load_selected_statuses(self):
        """Load persisted status filter from config, defaulting to all."""
        saved = getattr(cfg, "statuses", None)
        if saved:
            selected = {s for s in saved if s in self.status_options}
            if selected:
                return selected
        return set(self.status_options)

    def ordered_statuses(self):
        """Selected statuses in the canonical JOB_STATUSES order."""
        return [s for s in self.status_options if s in self.selected_statuses]

    def all_statuses_selected(self):
        return set(self.status_options).issubset(self.selected_statuses)

    def update_known_queues(self, jobs):
        """Track queue names seen in job data, preserving discovery order."""
        seen = set(self.known_queues)
        for job in jobs:
            queue = job.get("queue_name")
            if queue and queue not in seen:
                seen.add(queue)
                self.known_queues.append(queue)

    def visible_queues(self):
        return [q for q in self.known_queues if q not in self.hidden_queues]

    def filter_label(self):
        parts = []
        if self.all_statuses_selected():
            parts.append("ALL")
        elif not self.selected_statuses:
            parts.append("NONE")
        else:
            parts.append(",".join(self.ordered_statuses()))
        if self.hidden_queues:
            parts.append("queues:" + ",".join(self.visible_queues()))
        return " ".join(parts)

    def filter_by_status(self, jobs, selected_statuses):
        if set(self.status_options).issubset(selected_statuses):
            return jobs
        return [
            job
            for job in jobs
            if job.get("display_status", job.get("status")) in selected_statuses
        ]

    def filter_by_queue(self, jobs):
        if not self.hidden_queues:
            return jobs
        return [job for job in jobs if job.get("queue_name") not in self.hidden_queues]

    def current_allocation_name(self, block=False):
        """Name of the configured allocation, or None if not yet resolved.

        With ``block=True`` the allocations list is fetched synchronously so a
        name is returned even before the background cache has warmed up.
        """
        allocs = (
            allocations.fetch_allocations_blocking()
            if block
            else (allocations.list_allocations() or [])
        )
        for alloc in allocs:
            if alloc.get("id") == cfg.allocation_id:
                return alloc.get("name")
        return None

    def open_filter_menu(self):
        """Open the status/queue/allocation filter modal and persist changes."""
        allocs = allocations.allocations_for_workspace()
        alloc_by_name = {a.get("name"): a for a in allocs if a.get("name")}
        alloc_names = list(alloc_by_name.keys())
        current_alloc = next(
            (a.get("name") for a in allocs if a.get("id") == cfg.allocation_id), None
        )

        sections = [
            ("Statuses", self.status_options),
            ("Queues", self.known_queues),
            ("Allocation", alloc_names),
        ]
        selected = {(0, s) for s in self.selected_statuses}
        selected |= {(1, q) for q in self.visible_queues()}
        if current_alloc:
            selected.add((2, current_alloc))

        result = show_filter_menu(self.stdscr, sections, selected, radio_sections={2})

        self.selected_statuses = {item for (sec, item) in result if sec == 0}
        visible = {item for (sec, item) in result if sec == 1}
        self.hidden_queues = {q for q in self.known_queues if q not in visible}

        saved = {
            "statuses": self.ordered_statuses(),
            "hidden_queues": sorted(self.hidden_queues),
        }

        chosen_alloc = next((item for (sec, item) in result if sec == 2), None)
        chosen = alloc_by_name.get(chosen_alloc)
        if chosen and chosen.get("id") != cfg.allocation_id:
            saved["allocation_id"] = chosen["id"]
            # Jobs are scoped by region + allocation name, so follow the
            # allocation's region too (allocations may live in SR006/SR008/...).
            if chosen.get("region_key"):
                saved["region"] = chosen["region_key"]
            self.allocation_name = chosen_alloc
            self._reset_scope_caches()

        cfg.save(**saved)

    def _reset_scope_caches(self):
        """Drop cached job/allocation/queue data after scope changes."""
        reset_cached(list_jobs)
        allocations.reset_allocation_status_cache()
        nodes.reset_queue_occupancy_cache()
        reset_project_id_cache()
        self.all_jobs_data = []
        self.gpu_total = 0
        self.gpu_used = 0
        self.queue_occupancy = None
        self.known_queues = []

    def open_setup_menu(self):
        """Re-run workspace, allocation and queue selection."""
        if not _prompt_setup_reconfigure(self.stdscr):
            self.stdscr.nodelay(True)
            self.stdscr.timeout(200)
            self.draw_main_screen()
            return

        self._reset_scope_caches()
        self.allocation_name = self.current_allocation_name(block=True)
        self.stdscr.nodelay(True)
        self.stdscr.timeout(200)
        self.draw_main_screen()

    def open_free_nodes_report(self):
        """Open the scrollable free-nodes report for the configured queue.

        The node data is fetched once, when the screen is opened.
        """
        show_free_nodes_screen(
            self.stdscr,
            getattr(cfg, "queue_name", None),
            shared_queue_name=getattr(cfg, "shared_queue", "shared"),
            allocation_name=self.allocation_name,
        )
        self.stdscr.nodelay(True)
        self.stdscr.timeout(200)
        self.draw_main_screen()

    def api_status_filter(self, selected_statuses):
        if set(self.status_options).issubset(selected_statuses):
            return []
        api_statuses = set()
        for status in selected_statuses:
            if status in ("Pending", "Starting"):
                api_statuses.add("Pending")
            else:
                api_statuses.add(status)
        return list(api_statuses)

    def enrich_jobs_with_gpu_util(self, jobs, util_by_job):
        if not util_by_job:
            util_by_job = {}
        loading = is_gpu_util_loading()
        for job in jobs:
            job_name = job.get("job_name")
            job["gpu_util"] = util_by_job.get(job_name)
            job["gpu_util_pending"] = (
                loading
                and job.get("status") == "Running"
                and job_name not in util_by_job
            )

    def setup_signal_handlers(self):
        """Setup signal handlers for Ctrl+C."""

        def signal_handler(signum, frame):
            sys.exit(0)

        signal.signal(signal.SIGINT, signal_handler)

    def draw_header(self):
        """Draw the application header.

        Only the currently-revealed portion of the suffix is shown; the
        reveal counter is advanced concurrently by the header animation
        thread, so this reflects the typing progress at any moment.
        """
        height, width = self.stdscr.getmaxyx()
        header = self.header_prefix + self.header_suffix[: self.header_revealed]
        self.stdscr.addstr(0, 0, header[: width - 1], curses.color_pair(3) | curses.A_BOLD)
        # self.stdscr.addstr(1, 0, "="*min(len(header), width-1), curses.color_pair(3))
        self.stdscr.addstr(1, 0, "─" * width, curses.color_pair(3))
        if self.jobs_error:
            error_text = f"API error: {self.jobs_error} (showing cached jobs, retrying...)"
            self.stdscr.addstr(2, 0, error_text[: width - 1], curses.color_pair(5))

    def _paint_header_line(self):
        """Repaint just the header row (row 0). Caller must hold screen_lock."""
        height, width = self.stdscr.getmaxyx()
        header = self.header_prefix + self.header_suffix[: self.header_revealed]
        self.stdscr.move(0, 0)
        self.stdscr.clrtoeol()
        self.stdscr.addstr(0, 0, header[: width - 1], curses.color_pair(3) | curses.A_BOLD)
        self.stdscr.noutrefresh()
        curses.doupdate()

    def animate_header(self):
        """Type out the header suffix one symbol at a time (startup only).

        Runs in a background thread and only touches the header row, advancing
        the shared reveal counter on a timer. This lets the animation play
        smoothly even while the main loop is blocked fetching jobs. All curses
        writes are serialized with the main render pipeline via screen_lock.
        """
        total = len(self.header_suffix)
        for i in range(1, total + 1):
            time.sleep(0.08)
            self.header_revealed = i
            with self.screen_lock:
                self._paint_header_line()

    def draw_footer(self):
        """Draw the footer with GPU total and instructions."""
        height, width = self.stdscr.getmaxyx()
        # total_gpus = sum(job["GPUs"] for job in self.jobs_data)
        status = self.filter_label()
        filter_text = f" Filter: '{self.search_query}'" if self.search_query else ""
        esc_hint = "ESC: Clear filter" if self.search_query else "ESC/Ctrl+C: Quit"
        footer_text = f"[{status}]{filter_text} TAB: Filters | /: Search | Q: Nodes | S: Setup | ↑↓: Navigate | ENTER: Select | {esc_hint}"
        self.stdscr.addstr(
            height - 1, 0, footer_text[: width - 2], curses.color_pair(6)
        )

    @staticmethod
    def _usage_text(used, total):
        total = max(1, total)
        used = min(used, total)
        return f"{used} / {total} GPUs Used"

    def _draw_gpu_bar(self, bar_y, label, label_w, used, total, bar_width, bar_color):
        """Draw one aligned GPU bar: <label padded> <bar> <usage text>."""
        total = max(1, total)
        used = min(used, total)
        usage_text = self._usage_text(used, total)
        used_bar_len = int(bar_width * used / total)
        bar_str = "█" * used_bar_len + "░" * (bar_width - used_bar_len)

        cur_x = 1
        self.stdscr.addstr(bar_y, cur_x, label.ljust(label_w), curses.color_pair(2))
        cur_x += label_w + 1
        self.stdscr.addstr(bar_y, cur_x, bar_str[:bar_width], bar_color)
        cur_x += len(bar_str[:bar_width]) + 1
        self.stdscr.addstr(bar_y, cur_x, usage_text, curses.color_pair(2))

    def draw_gpu_usage(self):
        """Draw the allocation GPU bar and, below it, the queue occupancy bar.

        Both bars share a label width and bar width so they line up, with one
        empty line between them. The queue bar (cfg.queue_name) is omitted when
        no queue is configured.
        """
        height, width = self.stdscr.getmaxyx()
        alloc_label = self.allocation_name or "allocation"
        queue_name = getattr(cfg, "queue_name", None)
        queue_label = f"{queue_name} (queue)" if queue_name else None
        occ = self.queue_occupancy if queue_label else None

        # Shared geometry so both rows align (start of bar and of usage text).
        labels = [alloc_label] + ([queue_label] if queue_label else [])
        label_w = max(len(label) for label in labels)
        usage_w = len("0 / 0 GPUs Used")
        if self.gpu_total:
            usage_w = max(usage_w, len(self._usage_text(self.gpu_used, self.gpu_total)))
        if occ:
            usage_w = max(usage_w, len(self._usage_text(occ["used"], occ["total"])))
        bar_width = max(0, min(width - 4 - label_w - usage_w, 80))

        dots = "." * (int(time.time() * 1.2) % 4)

        # Allocation bar (row 3).
        if self.gpu_total == 0:
            self.stdscr.addstr(3, 1, ("Fetching gpus info" + dots)[: width - 2], curses.color_pair(2))
        else:
            self._draw_gpu_bar(
                3, alloc_label, label_w, self.gpu_used, self.gpu_total,
                bar_width, curses.color_pair(4),
            )

        # Empty line (row 4), the queue occupancy bar (row 5), empty line (row 6).
        if not queue_label:
            return
        if occ:
            self._draw_gpu_bar(
                5, queue_label, label_w, occ["used"], occ["total"],
                bar_width, curses.color_pair(7),
            )
        else:
            text = f"Fetching {queue_name} queue usage"
            self.stdscr.addstr(5, 1, (text + dots)[: width - 2], curses.color_pair(2))

    def draw_main_screen(self):
        """Draw the main screen with job list."""
        with self.screen_lock:
            self.stdscr.erase()
            self.jobs_window.erase()
            self.draw_header()
            self.draw_gpu_usage()
            draw_job_list(
                self.jobs_window,
                self.jobs_data,
                self.selected_job,
                self.prev_selected,
                self.scroll_offset,
            )
            self.draw_footer()

            self.stdscr.noutrefresh()
            self.jobs_window.noutrefresh()
            # self.stdscr.refresh()
            curses.doupdate()
            # self.jobs_window.refresh()

    def handle_search(self):
        """Handle search input."""
        curses.curs_set(1)  # Show cursor

        query = self.search_query

        while True:
            # Live update
            self.jobs_data = self.apply_filter(self.all_jobs_data, query)
            if self.selected_job >= len(self.jobs_data):
                self.selected_job = max(0, len(self.jobs_data) - 1)
            self.draw_main_screen()

            # Draw prompt over footer
            prompt = f"Filter: {query}"
            self.stdscr.move(self.height - 1, 0)
            self.stdscr.clrtoeol()
            self.stdscr.addstr(self.height - 1, 0, prompt, curses.color_pair(6))
            self.stdscr.refresh()

            key = self.stdscr.getch()

            if key in [curses.KEY_ENTER, 10, 13, curses.KEY_DOWN, curses.KEY_UP]:
                self.search_query = query
                break
            elif key == 27:  # ESC
                # Cancel search change
                break
            elif key in [curses.KEY_BACKSPACE, 127, 8]:
                if len(query) > 0:
                    query = query[:-1]
            elif 32 <= key <= 126:
                query += chr(key)

        curses.curs_set(0)  # Hide cursor
        self.jobs_data = self.apply_filter(self.all_jobs_data, self.search_query)
        if self.selected_job >= len(self.jobs_data):
            self.selected_job = max(0, len(self.jobs_data) - 1)

    def run(self):
        """Main application loop."""
        curses.curs_set(0)  # Hide cursor
        # Type out the header in parallel; the fetch/render loop starts
        # immediately and is never blocked by the animation.
        threading.Thread(target=self.animate_header, daemon=True).start()
        self.stdscr.nodelay(True)  # non-blocking input
        self.stdscr.timeout(200)

        # Resolve the current allocation up front so the very first job fetch
        # is scoped to it rather than the whole region.
        self.allocation_name = self.current_allocation_name(block=True)

        while True:
            status = self.api_status_filter(self.selected_statuses)

            response = list_jobs(
                api_key=cfg.workspace_api_key,
                workspace_id=cfg.workspace_id,
                region=cfg.region,
                allocation_name=self.allocation_name,
                status=status,
            )
            # The fetch runs in a background thread; None means the first
            # refresh hasn't landed yet, so keep whatever we already have.
            if response is not None:
                jobs, error = jobs_from_list_response(response)
                if error:
                    self.jobs_error = error
                else:
                    self.jobs_error = None
                    self.all_jobs_data = jobs

            gpu_util_by_job = get_job_gpu_utilization(self.all_jobs_data) or {}
            self.enrich_jobs_with_gpu_util(self.all_jobs_data, gpu_util_by_job)
            apply_display_status(self.all_jobs_data)
            self.update_known_queues(self.all_jobs_data)
            self.all_jobs_data = self.filter_by_status(
                self.all_jobs_data, self.selected_statuses
            )
            self.all_jobs_data = self.filter_by_queue(self.all_jobs_data)

            self.jobs_data = self.apply_filter(self.all_jobs_data, self.search_query)

            # Adjust selected_job if out of bounds
            if self.selected_job >= len(self.jobs_data):
                self.selected_job = max(0, len(self.jobs_data) - 1)

            if self.allocation_name is None:
                self.allocation_name = self.current_allocation_name(block=True)

            alloc_status = allocations.get_allocation_status()
            if alloc_status:
                gpu = alloc_status["gpu"]
                self.gpu_total = int(gpu["all"])
                self.gpu_used = int(gpu["current"])
            else:
                self.gpu_total = 0
                self.gpu_used = 0

            if getattr(cfg, "queue_name", None):
                self.queue_occupancy = nodes.get_queue_occupancy()

            self.draw_main_screen()

            key = self.stdscr.getch()

            if key == 27:
                if self.search_query:
                    self.search_query = ""
                else:
                    break
            elif key == 3:  # Ctrl+C
                break
            elif key == curses.KEY_UP and self.selected_job > 0:
                self.prev_selected = self.selected_job
                self.selected_job -= 1
            elif key == curses.KEY_DOWN and self.selected_job < len(self.jobs_data) - 1:
                self.prev_selected = self.selected_job
                self.selected_job += 1
            elif key == ord("\n") or key == curses.KEY_ENTER:
                show_action_menu(self.jobs_data, self.selected_job, self.stdscr)
            elif key == ord("/"):
                self.handle_search()
            elif key in (ord("q"), ord("Q")):
                self.open_free_nodes_report()
            elif key in (ord("s"), ord("S")):
                self.open_setup_menu()
            elif key == ord("\t"):
                self.open_filter_menu()
            elif key == curses.KEY_RESIZE:
                self.height, self.width = self.stdscr.getmaxyx()
                self.resize_jobs_window()
                self.draw_main_screen()


def _prompt_startup_selection(stdscr):
    """Prompt for workspace, allocation and queue when not yet configured.

    Returns True if startup can continue, False if the user aborted a prompt.
    """
    if not cfg.region:
        chosen = show_workspace_menu(stdscr, WORKSPACES)
        if not chosen:
            return False
        cfg.save(region=chosen)

    if not cfg.allocation_id:
        allocs = allocations.allocations_for_workspace()
        alloc_names = sorted(a.get("name") for a in allocs if a.get("name"))
        if not alloc_names:
            show_notification(
                stdscr,
                "No allocations available for this workspace.",
            )
            return False
        chosen_name = show_workspace_menu(
            stdscr, alloc_names, title="Select an allocation"
        )
        if not chosen_name:
            return False
        chosen = next(a for a in allocs if a.get("name") == chosen_name)
        saved = {"allocation_id": chosen["id"]}
        if chosen.get("region_key"):
            saved["region"] = chosen["region_key"]
        cfg.save(**saved)

    if not getattr(cfg, "queue_name", None):
        try:
            queue_names = nodes.queues_with_nodes(cfg.allocation_id)
        except Exception:
            queue_names = []
        if not queue_names:
            show_notification(
                stdscr,
                "No queues with nodes available for this allocation.",
            )
            return False
        chosen_queue = show_workspace_menu(
            stdscr, queue_names, title="Select a queue"
        )
        if not chosen_queue:
            return False
        cfg.save(queue_name=chosen_queue)

    return True


def _prompt_setup_reconfigure(stdscr):
    """Re-run workspace, allocation and queue selection.

    All three prompts are always shown. Choices are persisted only after the
    queue step succeeds; Esc/Ctrl+C at any step aborts without changing config.
    """
    chosen = show_workspace_menu(stdscr, WORKSPACES)
    if not chosen:
        return False
    saved = {"region": chosen}

    allocs = allocations.allocations_for_workspace()
    alloc_names = sorted(a.get("name") for a in allocs if a.get("name"))
    if not alloc_names:
        show_notification(
            stdscr,
            "No allocations available for this workspace.",
        )
        return False
    chosen_name = show_workspace_menu(
        stdscr, alloc_names, title="Select an allocation"
    )
    if not chosen_name:
        return False
    chosen_alloc = next(a for a in allocs if a.get("name") == chosen_name)
    saved["allocation_id"] = chosen_alloc["id"]
    if chosen_alloc.get("region_key"):
        saved["region"] = chosen_alloc["region_key"]

    try:
        queue_names = nodes.queues_with_nodes(chosen_alloc["id"])
    except Exception:
        queue_names = []
    if not queue_names:
        show_notification(
            stdscr,
            "No queues with nodes available for this allocation.",
        )
        return False
    chosen_queue = show_workspace_menu(
        stdscr, queue_names, title="Select a queue"
    )
    if not chosen_queue:
        return False
    saved["queue_name"] = chosen_queue

    cfg.save(**saved)
    return True


def main(stdscr):
    """Main function to run the job monitor."""
    if not cfg.region or not cfg.allocation_id or not getattr(cfg, "queue_name", None):
        setup_colors()
    if not _prompt_startup_selection(stdscr):
        return

    app = JobMonitor(stdscr)
    app.run()


def main_wrapper():
    if cfg.creds_missing:
        print(CREDS_MISSING_MSG, file=sys.stderr)
        sys.exit(1)
    try:
        os.environ.setdefault("ESCDELAY", "25")
        curses.wrapper(main)
    except KeyboardInterrupt:
        print("\nExiting...")
        sys.exit(0)


if __name__ == "__main__":
    main_wrapper()
