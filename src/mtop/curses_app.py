#!/usr/bin/env python3

import curses
import os
import random
import sys
import threading
import time
import logging

from mtop.cloud import allocations
from mtop.cloud import nodes
from mtop.cloud.jobs import (
    JOB_STATUSES,
    enrich_job_priorities,
    get_job_nodes,
    jobs_from_list_response,
    list_jobs,
    reset_priority_cache,
)
from mtop.cloud.monitoring import (
    apply_display_status,
    get_job_gpu_utilization,
    is_gpu_util_loading,
    reset_monitoring_cache,
)

from .config import CREDS_MISSING_MSG, config as cfg
from mtop.clipboard import copy_to_clipboard
from mtop.utils import reset_cached
from mtop.ui.job_list import ALL_COLUMNS, draw_job_list, resolve_columns
from mtop.ui.mouse import (
    enable_mouse,
    is_left_click,
    mouse_event,
    wheel_direction,
)
from mtop.ui.notifications import show_notification
from mtop.ui.action_menu import show_action_menu
from mtop.ui.status_filter_menu import show_filter_menu
from mtop.ui.workspace_menu import show_workspace_menu
from mtop.ui.resource_screen import show_resource_screen
from mtop.ui.free_nodes_screen import show_free_nodes_screen
from mtop.ui.tags_screen import show_tags_screen
from mtop.ui.tabs import (
    ALWAYS_ENABLED,
    TAB_DEFS,
    draw_hints,
    draw_tabs,
    enabled_tab_keys,
    hint_at,
    tab_at,
    tab_enabled,
    tab_for_number,
)

logging.basicConfig(filename="debug.log", level=logging.INFO)

# Selectable workspaces (API ``region``) offered on first launch when none is
# configured yet; the choice is persisted to config.toml as ``region``.
WORKSPACES = ["DGX2-MT", "A100-MT", "SR003", "SR004", "SR005", "SR006", "SR008"]

# Rank used to sort the compact priority column meaningfully (H < M < L).
PRIORITY_RANK = {
    "high": 0,
    "medium": 1,
    "shared-medium": 1,
    "low": 2,
    "shared-low": 2,
}


def _duration_seconds(value):
    """Parse a duration string like ``"1234s"`` into seconds for sorting."""
    try:
        return int(str(value).rstrip("s"))
    except (TypeError, ValueError):
        return 0


# Sort keys for the "S" sort modal, one per job-table column.
SORT_KEYS = {
    "Job Name": lambda job: str(job.get("job_name") or "").lower(),
    "Status": lambda job: str(
        job.get("display_status", job.get("status") or "")
    ).lower(),
    "P": lambda job: PRIORITY_RANK.get(
        (job.get("priority_class") or "").lower(), len(PRIORITY_RANK)
    ),
    "Description": lambda job: str(job.get("job_desc") or "").lower(),
    "Queue": lambda job: str(job.get("queue_name") or "").lower(),
    "Created": lambda job: str(job.get("created_dt") or ""),
    "GPUs": lambda job: int(job.get("gpu_count") or 0),
    "Utlz": lambda job: (
        -1.0 if job.get("gpu_util") is None else float(job.get("gpu_util"))
    ),
    "Instance Type": lambda job: str(job.get("instance_type") or "").lower(),
    "Duration": lambda job: _duration_seconds(job.get("duration")),
}

DEFAULT_SORT_COLUMN = "Created"
DEFAULT_SORT_DESCENDING = True

# Footer hint actions mapped to the keypress that triggers them, so a mouse
# click on a hint can be dispatched through the normal key handling.
FOOTER_HINT_KEYS = {
    "filter": ord("\t"),
    "search": ord("/"),
    "sort": ord("S"),
    "columns": ord("C"),
}

# Row where the Settings tab draws its first editable field.
SETTINGS_FIELDS_TOP = 3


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
        self.jobs_data = []
        self.jobs_error = None
        self.expanded_job_names = set()
        self.job_nodes_cache = {}
        self.job_nodes_lock = threading.Lock()
        # Sort column/direction persisted from the "S" sort modal; defaults to
        # Created descending (newest jobs first).
        sort_column = getattr(cfg, "sort_column", None)
        self.sort_column = (
            sort_column if sort_column in SORT_KEYS else DEFAULT_SORT_COLUMN
        )
        sort_descending = getattr(cfg, "sort_descending", None)
        self.sort_descending = (
            DEFAULT_SORT_DESCENDING if sort_descending is None else sort_descending
        )
        # Visible job-table columns persisted from the "C" columns modal;
        # defaults to all columns. Also limits the "S" sort menu variants.
        self.visible_columns = resolve_columns(getattr(cfg, "columns", None))
        # Occupancy of the configured queue (cfg.queue_name) on its own nodes;
        # refreshed from the rate-limited /nodes endpoint in the background.
        self.queue_occupancy = None
        self.gpu_total = 0
        self.gpu_used = 0
        self.height, self.width = stdscr.getmaxyx()
        jobs_height = max(1, self.height - 8)
        jobs_y = 7 if self.height > 8 else 0
        self.jobs_window = curses.newwin(
            jobs_height,
            max(1, self.width),
            jobs_y,
            0,
        )
        # Click-to-copy hit-testing: Job Name column width and the row spans
        # (in jobs_window coordinates) recorded by the last draw_job_list.
        self.job_name_col_width = 0
        self.job_row_spans = []
        # Clickable footer hints: (action, start_x, end_x) spans recorded by
        # the last draw_footer.
        self.footer_hint_spans = []
        # Transient footer notice (e.g. "Copied: <job>") with an expiry.
        self.notice_text = None
        self.notice_until = 0.0
        # Static prefix stays put; only the suffix is typed out on startup.
        # The reveal counter is advanced by a background thread so the typing
        # animation runs in parallel with the (potentially blocking) job fetch
        # and render pipeline. All curses output is serialized via screen_lock.
        self.header_prefix = "MTOP"
        self.header_suffix = f" - {random.choice(HEADER_PHRASES)}"
        self.header_revealed = 0
        self.screen_lock = threading.Lock()

    def resize_jobs_window(self):
        self.jobs_window.resize(max(1, self.height - 8), max(1, self.width))
        self.jobs_window.mvwin(7 if self.height > 8 else 0, 0)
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
            queue = str(job.get("queue_name", "")).lower()

            if (
                query in name
                or query in desc
                or query in status
                or query in instance
                or query in queue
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
            if (
                job.get("display_status", job.get("status"))
                in selected_statuses
                or (
                    "InQueue" in selected_statuses
                    and job.get("in_queue", False)
                    and job.get("display_status", job.get("status")) == "Pending"
                )
            )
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
        try:
            allocs = allocations.allocations_for_workspace()
        except Exception as exc:
            allocs = []
            show_notification(self.stdscr, f"Failed to load allocations: {exc}")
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

        def apply_live_filter(selection):
            self.selected_statuses = {
                item for (section, item) in selection if section == 0
            }
            visible = {item for (section, item) in selection if section == 1}
            self.hidden_queues = {
                queue for queue in self.known_queues if queue not in visible
            }
            jobs = self.filter_by_status(
                self.all_jobs_data,
                self.selected_statuses,
            )
            jobs = self.filter_by_queue(jobs)
            self.jobs_data = self.sort_jobs(
                self.apply_filter(jobs, self.search_query)
            )
            self.selected_job = min(
                self.selected_job,
                max(0, len(self.jobs_data) - 1),
            )
            self.draw_main_screen(flush=False)

        result = show_filter_menu(
            self.stdscr,
            sections,
            selected,
            radio_sections={2},
            on_change=apply_live_filter,
        )
        apply_live_filter(result)
        # Allocation applies only on close: it resets caches and is not live.

        saved = {
            "statuses": self.ordered_statuses(),
            "hidden_queues": sorted(self.hidden_queues),
        }

        chosen_alloc = next((item for (sec, item) in result if sec == 2), None)
        chosen = alloc_by_name.get(chosen_alloc)
        if chosen and chosen.get("id") != cfg.allocation_id:
            change_scope = True
            saved["allocation_id"] = chosen["id"]
            # Jobs are scoped by region + allocation name, so follow the
            # allocation's region too (allocations may live in SR006/SR008/...).
            if chosen.get("region_key"):
                saved["region"] = chosen["region_key"]
            try:
                queue_names = nodes.queues_with_nodes(chosen["id"])
            except Exception:
                queue_names = []
            current_queue = getattr(cfg, "queue_name", None)
            if not queue_names:
                change_scope = False
                show_notification(self.stdscr, "No queues available for allocation")
            elif current_queue not in queue_names:
                chosen_queue = show_workspace_menu(
                    self.stdscr,
                    queue_names,
                    title="Select a queue",
                )
                if chosen_queue:
                    saved["queue_name"] = chosen_queue
                else:
                    change_scope = False
            if change_scope:
                self.allocation_name = chosen_alloc
                self._reset_scope_caches()
            else:
                saved.pop("allocation_id", None)
                saved.pop("region", None)

        cfg.save(**saved)
        self.stdscr.nodelay(False)
        self.stdscr.timeout(200)

    def _reset_scope_caches(self):
        """Drop cached job/allocation/queue data after scope changes."""
        reset_cached(list_jobs)
        reset_cached(allocations.list_allocations)
        allocations.reset_allocation_status_cache()
        nodes.reset_queue_occupancy_cache()
        reset_priority_cache()
        reset_monitoring_cache()
        self.all_jobs_data = []
        self.gpu_total = 0
        self.gpu_used = 0
        self.queue_occupancy = None
        self.known_queues = []
        self.expanded_job_names.clear()
        with self.job_nodes_lock:
            self.job_nodes_cache.clear()

    def _draw_settings_screen(self, fields, selected):
        """Draw the Settings tab: a list of fields with their current values."""
        with self.screen_lock:
            self.stdscr.erase()
            height, width = self.stdscr.getmaxyx()
            try:
                self.stdscr.addstr(
                    0, 0, "Settings"[: max(0, width - 1)],
                    curses.color_pair(3) | curses.A_BOLD,
                )
                self.stdscr.addstr(
                    1, 0, "─" * max(0, width - 1), curses.color_pair(3)
                )
            except curses.error:
                pass
            enabled = set(enabled_tab_keys())
            values = {
                "Workspace": cfg.region or "—",
                "Allocation": self.allocation_name or "—",
                "Queue": getattr(cfg, "queue_name", None) or "—",
                "Tabs": ", ".join(
                    label for key, label in TAB_DEFS if key in enabled
                ),
            }
            label_w = max(len(field) for field in fields)
            start_row = SETTINGS_FIELDS_TOP
            for i, field in enumerate(fields):
                attr = curses.color_pair(1) if i == selected else curses.color_pair(2)
                text = f"  {field.ljust(label_w)} : {values.get(field, '—')}"
                try:
                    self.stdscr.addstr(
                        start_row + i,
                        1,
                        text.ljust(max(0, width - 2))[: max(0, width - 2)],
                        attr,
                    )
                except curses.error:
                    pass

            row = height - 1
            tabs_end = self._draw_tabs(row, active="settings")
            hint = "↑↓ select · Enter change · Esc back · Ctrl+C quit"
            hint_x = tabs_end + 2
            if hint_x < width - 1:
                try:
                    self.stdscr.addstr(
                        row,
                        hint_x,
                        hint[: max(0, width - 1 - hint_x)],
                        curses.color_pair(6),
                    )
                except curses.error:
                    pass
            self.stdscr.noutrefresh()
            curses.doupdate()

    def _edit_workspace_field(self):
        """Modal single-select for the workspace (region)."""
        chosen = show_workspace_menu(
            self.stdscr, WORKSPACES, title="Select a workspace"
        )
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)
        if not chosen or chosen == cfg.region:
            return
        cfg.save(region=chosen)
        self._reset_scope_caches()
        try:
            self.allocation_name = self.current_allocation_name(block=True)
        except Exception as exc:
            self.allocation_name = None
            show_notification(self.stdscr, f"Failed to resolve allocation: {exc}")

    def _edit_allocation_field(self):
        """Modal single-select for the allocation, scoping the whole app."""
        try:
            allocs = allocations.allocations_for_workspace()
        except Exception as exc:
            show_notification(self.stdscr, f"Failed to load allocations: {exc}")
            return
        alloc_by_name = {a.get("name"): a for a in allocs if a.get("name")}
        names = sorted(alloc_by_name)
        if not names:
            show_notification(self.stdscr, "No allocations available for workspace")
            return
        chosen_name = show_workspace_menu(
            self.stdscr, names, title="Select an allocation"
        )
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)
        if not chosen_name:
            return
        chosen = alloc_by_name[chosen_name]
        if chosen.get("id") == cfg.allocation_id:
            return
        saved = {"allocation_id": chosen["id"]}
        # Jobs are scoped by region + allocation name, so follow the
        # allocation's region too.
        if chosen.get("region_key"):
            saved["region"] = chosen["region_key"]
        try:
            queue_names = nodes.queues_with_nodes(chosen["id"])
        except Exception:
            queue_names = []
        if not queue_names:
            show_notification(self.stdscr, "No queues available for allocation")
            return
        current_queue = getattr(cfg, "queue_name", None)
        if current_queue not in queue_names:
            chosen_queue = show_workspace_menu(
                self.stdscr, queue_names, title="Select a queue"
            )
            self.stdscr.nodelay(False)
            self.stdscr.timeout(-1)
            if not chosen_queue:
                return
            saved["queue_name"] = chosen_queue
        cfg.save(**saved)
        self.allocation_name = chosen_name
        self._reset_scope_caches()

    def _edit_queue_field(self):
        """Modal single-select for the queue owning at least one node."""
        try:
            queue_names = nodes.queues_with_nodes(cfg.allocation_id)
        except Exception as exc:
            show_notification(self.stdscr, f"Failed to load queues: {exc}")
            return
        if not queue_names:
            show_notification(self.stdscr, "No queues with nodes for allocation")
            return
        chosen = show_workspace_menu(
            self.stdscr, queue_names, title="Select a queue"
        )
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)
        if not chosen or chosen == getattr(cfg, "queue_name", None):
            return
        cfg.save(queue_name=chosen)
        self._reset_scope_caches()

    def _edit_tabs_field(self):
        """Modal multi-select for the enabled bottom-panel tabs.

        Settings is not among the options and always stays enabled (it is
        the only way back to this modal). Jobs can be disabled: its tab and
        number shortcut disappear, though the main screen still shows jobs.
        The choice is persisted to config.toml (``tabs``) and tab numbers
        adapt to the enabled set on the next redraw.
        """
        selectable = [td for td in TAB_DEFS if td[0] not in ALWAYS_ENABLED]
        labels = dict(selectable)
        items = [label for _, label in selectable]
        enabled = set(enabled_tab_keys())
        selected = {
            (0, labels[key])
            for key, _ in selectable
            if key in enabled
        }
        result = show_filter_menu(
            self.stdscr,
            [("Tabs", items)],
            selected,
            modal_title="Tabs",
        )
        chosen = {item for (sec, item) in result if sec == 0}
        tabs = [key for key, label in selectable if label in chosen]
        tabs += [key for key in ALWAYS_ENABLED if key not in tabs]
        cfg.save(tabs=tabs)
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)

    def open_settings_view(self):
        """Settings tab: workspace/allocation/queue fields, each editable via
        a modal single-select menu opened with Enter.

        Returns the key of the tab to switch to ("jobs", "queue", "jupyter",
        "nodes", "tags") or "quit".
        """
        setup_colors()
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)
        fields = ["Workspace", "Allocation", "Queue", "Tabs"]
        selected = 0
        while True:
            self._draw_settings_screen(fields, selected)
            key = self.stdscr.getch()
            if key == 3:  # Ctrl+C
                return "quit"
            if key == 27:
                return "jobs"
            if key == ord("Q") and tab_enabled("queue"):
                return "queue"
            dest = tab_for_number(key)
            if dest == "settings":
                continue
            if dest:
                return dest
            edit_field = None
            if key == curses.KEY_UP:
                selected = (selected - 1) % len(fields)
            elif key == curses.KEY_DOWN:
                selected = (selected + 1) % len(fields)
            elif key == curses.KEY_MOUSE:
                event = mouse_event()
                direction = wheel_direction(event)
                if direction:
                    selected = (selected + direction) % len(fields)
                elif event is not None and is_left_click(event[2]):
                    click_x, click_y = event[0], event[1]
                    height, width = self.stdscr.getmaxyx()
                    if click_y == height - 1:
                        dest = tab_at(click_x, width)
                        if dest and dest != "settings":
                            return dest
                    else:
                        index = click_y - SETTINGS_FIELDS_TOP
                        if 0 <= index < len(fields):
                            selected = index
                            edit_field = fields[index]
            elif key in (ord("\n"), curses.KEY_ENTER):
                edit_field = fields[selected]
            if edit_field:
                if edit_field == "Workspace":
                    self._edit_workspace_field()
                elif edit_field == "Allocation":
                    self._edit_allocation_field()
                elif edit_field == "Queue":
                    self._edit_queue_field()
                else:
                    self._edit_tabs_field()
                setup_colors()
                self.stdscr.nodelay(False)
                self.stdscr.timeout(-1)

    def sort_jobs(self, jobs):
        key_fn = SORT_KEYS.get(self.sort_column, SORT_KEYS[DEFAULT_SORT_COLUMN])
        return sorted(
            jobs,
            key=lambda job: (key_fn(job), str(job.get("job_name") or "").lower()),
            reverse=self.sort_descending,
        )

    def open_sort_menu(self):
        """Open the sort modal: column (radio) + direction (radio), persisted.

        Only the currently visible columns (see the "C" columns modal) are
        offered as sort variants.
        """
        sections = [
            ("Sort by", list(self.visible_columns)),
            ("Direction", ["Ascending", "Descending"]),
        ]

        def current_selection():
            direction = "Descending" if self.sort_descending else "Ascending"
            return {(0, self.sort_column), (1, direction)}

        def apply_live(selection):
            column = next((item for (sec, item) in selection if sec == 0), None)
            direction = next((item for (sec, item) in selection if sec == 1), None)
            if column in SORT_KEYS:
                self.sort_column = column
            if direction:
                self.sort_descending = direction == "Descending"
            self.jobs_data = self.sort_jobs(self.jobs_data)
            self.selected_job = min(
                self.selected_job,
                max(0, len(self.jobs_data) - 1),
            )
            self.draw_main_screen(flush=False)

        result = show_filter_menu(
            self.stdscr,
            sections,
            current_selection(),
            radio_sections={0, 1},
            on_change=apply_live,
            modal_title="Sort",
        )
        apply_live(result)
        cfg.save(
            sort_column=self.sort_column,
            sort_descending=self.sort_descending,
        )
        self.stdscr.nodelay(False)
        self.stdscr.timeout(200)

    def open_columns_menu(self):
        """Open the columns modal: multi-select of job-table columns.

        The table re-renders live while the menu is open, and the choice is
        persisted to config.toml (``columns``). An empty selection is ignored
        so at least one column always stays visible.
        """
        sections = [("Columns", list(ALL_COLUMNS))]
        selected = {(0, c) for c in self.visible_columns}

        def apply_live(selection):
            chosen = {item for (sec, item) in selection if sec == 0}
            if not chosen:
                return
            self.visible_columns = [c for c in ALL_COLUMNS if c in chosen]
            self.draw_main_screen(flush=False)

        result = show_filter_menu(
            self.stdscr,
            sections,
            selected,
            on_change=apply_live,
            modal_title="Columns",
        )
        apply_live(result)
        cfg.save(columns=list(self.visible_columns))
        self.stdscr.nodelay(False)
        self.stdscr.timeout(200)

    def _job_labels(self):
        """Map job name -> description for workspace workloads (Nodes/Queue)."""
        return {
            job.get("job_name"): job.get("job_desc") or job.get("job_name")
            for job in self.all_jobs_data
            if job.get("job_name")
        }

    def open_resource_view(self, mode):
        """Nodes/Jupyter tab. Returns the next tab key or "quit"."""
        allowed_queues = set(self.visible_queues())
        if not self.known_queues and getattr(cfg, "queue_name", None):
            allowed_queues.add(cfg.queue_name)
        return show_resource_screen(
            self.stdscr,
            mode,
            self.allocation_name,
            allowed_queues,
            self._job_labels(),
        )

    def open_queue_view(self):
        """Queue tab: scrollable free-nodes report for the configured queue.

        The node data is fetched once, when the tab is opened. Returns the
        next tab key or "quit".
        """
        return show_free_nodes_screen(
            self.stdscr,
            getattr(cfg, "queue_name", None),
            shared_queue_name=getattr(cfg, "shared_queue", "shared"),
            allocation_name=self.allocation_name,
            job_labels=self._job_labels(),
        )

    def open_tags_view(self):
        """Tags tab: GPUs of running jobs grouped by description #tag.

        The queue filter is initialized from the queues visible on the Jobs
        tab. Returns the next tab key or "quit".
        """
        allowed_queues = set(self.visible_queues())
        if not self.known_queues and getattr(cfg, "queue_name", None):
            allowed_queues.add(cfg.queue_name)
        return show_tags_screen(
            self.stdscr,
            self.allocation_name,
            initial_queues=allowed_queues,
            header=self.header_prefix + self.header_suffix,
        )

    def _switch_view(self, target):
        """Run tab views until the user returns to the Jobs tab or quits.

        Each view returns the key of the tab to switch to next ("jobs",
        "queue", "jupyter", "nodes", "tags", "settings") or "quit".
        """
        while target not in ("jobs", "quit"):
            if target == "settings":
                target = self.open_settings_view()
            elif target == "queue":
                target = self.open_queue_view()
            elif target == "tags":
                target = self.open_tags_view()
            else:  # "jupyter" / "nodes"
                target = self.open_resource_view(target)
        self.stdscr.nodelay(False)
        self.stdscr.timeout(200)
        self.draw_main_screen()
        return target

    def toggle_job_nodes(self):
        if not self.jobs_data:
            return
        job_name = self.jobs_data[self.selected_job].get("job_name")
        if not job_name:
            return
        if job_name in self.expanded_job_names:
            self.expanded_job_names.discard(job_name)
            return
        self.expanded_job_names.add(job_name)
        self._schedule_job_nodes_fetch(job_name)

    def _schedule_job_nodes_fetch(self, job_name):
        """Fetch a job's nodes on a background thread (30s cache freshness)."""
        now = time.time()
        with self.job_nodes_lock:
            cached = self.job_nodes_cache.get(job_name)
            if cached and now - cached.get("updated_at", 0) < 30:
                return
            self.job_nodes_cache[job_name] = {
                "loading": True,
                "nodes": [],
                "error": None,
                "updated_at": 0,
            }

        def load():
            try:
                node_names = get_job_nodes(
                    job_name,
                    cfg.workspace_api_key,
                    cfg.workspace_id,
                )
                result = {
                    "loading": False,
                    "nodes": node_names,
                    "error": None,
                    "updated_at": time.time(),
                }
            except Exception as exc:
                result = {
                    "loading": False,
                    "nodes": [],
                    "error": str(exc),
                    "updated_at": time.time(),
                }
            with self.job_nodes_lock:
                self.job_nodes_cache[job_name] = result

        threading.Thread(target=load, daemon=True).start()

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

    def draw_header(self):
        """Draw the application header.

        Only the currently-revealed portion of the suffix is shown; the
        reveal counter is advanced concurrently by the header animation
        thread, so this reflects the typing progress at any moment.
        """
        height, width = self.stdscr.getmaxyx()
        header = self.header_prefix + self.header_suffix[: self.header_revealed]
        try:
            self.stdscr.addstr(
                0,
                0,
                header[: max(0, width - 1)],
                curses.color_pair(3) | curses.A_BOLD,
            )
            if height > 1:
                self.stdscr.addstr(1, 0, "─" * max(0, width - 1), curses.color_pair(3))
            if self.jobs_error and height > 6:
                error_text = f"API error: {self.jobs_error} (cached data)"
                self.stdscr.addstr(
                    6,
                    0,
                    error_text[: max(0, width - 1)],
                    curses.color_pair(5),
                )
        except curses.error:
            pass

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

    def _draw_tabs(self, row, active="jobs"):
        """Draw the tab panel at ``row`` starting from the left edge.

        Only the currently active tab is colored; the others are dimmed.
        Returns the x position just after the last drawn tab.
        """
        return draw_tabs(self.stdscr, row, active=active)

    def draw_footer(self):
        """Draw the footer: tabs on the bottom-left, statuses on the right.

        Tabs and the actionable hints (filters/search/sort/columns) are
        clickable; the hint click spans are recorded in footer_hint_spans.
        """
        height, width = self.stdscr.getmaxyx()
        status = self.filter_label()
        filter_text = f" Filter: '{self.search_query}'" if self.search_query else ""
        status_text = f"[{status}]{filter_text}"
        esc_hint = "Esc: clear search" if self.search_query else "Ctrl+C: quit"
        # (text, action) hint segments; None action = informational only.
        if self.notice_text and time.monotonic() < self.notice_until:
            hint_segments = [(self.notice_text, None)]
        else:
            hint_segments = [
                ("Tab filters", "filter"),
                ("/ search", "search"),
                ("S sort", "sort"),
                ("C columns", "columns"),
                ("↑↓ select", None),
                ("N nodes", None),
                ("Enter", None),
                (esc_hint, None),
            ]
        row = height - 1

        # Tabs panel in the bottom-left corner.
        tabs_end = self._draw_tabs(row)

        # Statuses right-aligned on the same row.
        status_x = max(tabs_end + 1, width - 1 - len(status_text))
        try:
            if status_x < width - 1:
                self.stdscr.addstr(
                    row,
                    status_x,
                    status_text[: max(0, width - 1 - status_x)],
                    curses.color_pair(6),
                )
        except curses.error:
            pass

        # Hints fill the space between the tabs and the statuses.
        hint_x = tabs_end + 2
        hint_space = status_x - hint_x - 1
        self.footer_hint_spans = (
            draw_hints(self.stdscr, row, hint_x, hint_segments, hint_space)
            if hint_space > 0
            else []
        )

    @staticmethod
    def _usage_text(used, total):
        total = max(0, total)
        used = min(max(0, used), total) if total else 0
        return f"{used} / {total} GPUs Used"

    def _draw_gpu_bar(
        self,
        bar_y,
        label,
        label_w,
        used,
        total,
        bar_width,
        bar_color,
        suffix="",
    ):
        """Draw one aligned GPU bar: <label padded> <bar> <usage text>."""
        display_total = max(0, total)
        used = min(max(0, used), display_total) if display_total else 0
        usage_text = self._usage_text(used, display_total) + suffix
        denominator = max(1, display_total)
        used_bar_len = int(bar_width * used / denominator)
        bar_str = "█" * used_bar_len + "░" * (bar_width - used_bar_len)

        if bar_width < 1:
            _, width = self.stdscr.getmaxyx()
            text = f"{label} {usage_text}"
            try:
                self.stdscr.addstr(
                    bar_y,
                    1,
                    text[: max(0, width - 2)],
                    curses.color_pair(2),
                )
            except curses.error:
                pass
            return

        cur_x = 1
        try:
            self.stdscr.addstr(
                bar_y,
                cur_x,
                label.ljust(label_w),
                curses.color_pair(2),
            )
            cur_x += label_w + 1
            self.stdscr.addstr(bar_y, cur_x, bar_str[:bar_width], bar_color)
            cur_x += len(bar_str[:bar_width]) + 1
            self.stdscr.addstr(bar_y, cur_x, usage_text, curses.color_pair(2))
        except curses.error:
            pass

    def draw_gpu_usage(self):
        """Draw the allocation GPU bar and, below it, the queue occupancy bar.

        Both bars share a label width and bar width so they line up, with one
        empty line between them. The queue bar (cfg.queue_name) is omitted when
        no queue is configured.
        """
        height, width = self.stdscr.getmaxyx()
        if height < 7 or width < 20:
            return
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
            queue_usage = self._usage_text(occ["used"], occ["total"])
            breakdown = [
                f"jobs {occ.get('jobs_used', 0)}",
                f"jupyter {occ.get('jupyter_used', 0)}",
            ]
            if occ.get("reclaimable"):
                breakdown.append(f"shared {occ['reclaimable']}")
            queue_usage += f" ({', '.join(breakdown)})"
            usage_w = max(usage_w, len(queue_usage))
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
                f" ({', '.join(breakdown)})",
            )
        else:
            text = f"Fetching {queue_name} queue usage"
            self.stdscr.addstr(5, 1, (text + dots)[: width - 2], curses.color_pair(2))

    def set_notice(self, text, seconds=2.0):
        """Show a transient message in the footer for ``seconds``."""
        self.notice_text = text
        self.notice_until = time.monotonic() + seconds

    def copy_job_name_at(self, x, y):
        """Copy the job name under a left-click at screen coords (x, y).

        Uses the layout recorded by the last draw_job_list call: the click
        has to land inside the Job Name column of a drawn job row.
        """
        win_y, win_x = self.jobs_window.getbegyx()
        col = x - win_x
        row = y - win_y
        if not 0 <= col < self.job_name_col_width:
            return
        for job_name, first_row, last_row in self.job_row_spans:
            if first_row <= row <= last_row and job_name:
                if copy_to_clipboard(str(job_name)):
                    self.set_notice(f"Copied: {job_name}")
                else:
                    self.set_notice("Copy failed: no clipboard terminal")
                self.draw_main_screen()
                return

    def draw_main_screen(self, flush=True):
        """Draw the main screen with job list."""
        with self.screen_lock:
            self.stdscr.erase()
            self.jobs_window.erase()
            self.draw_header()
            self.draw_gpu_usage()
            with self.job_nodes_lock:
                node_states = {
                    job_name: dict(self.job_nodes_cache.get(job_name, {}))
                    for job_name in self.expanded_job_names
                }
            self.job_name_col_width, self.job_row_spans = draw_job_list(
                self.jobs_window,
                self.jobs_data,
                self.selected_job,
                self.prev_selected,
                self.scroll_offset,
                self.expanded_job_names,
                node_states,
                columns=self.visible_columns,
            )
            self.draw_footer()

            self.stdscr.noutrefresh()
            self.jobs_window.noutrefresh()
            if flush:
                curses.doupdate()

    def handle_search(self):
        """Handle search input."""
        curses.curs_set(1)  # Show cursor
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)

        query = self.search_query

        while True:
            # Live update
            visible = self.filter_by_status(
                self.all_jobs_data,
                self.selected_statuses,
            )
            visible = self.filter_by_queue(visible)
            self.jobs_data = self.sort_jobs(self.apply_filter(visible, query))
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
            elif key == 3:
                break
            elif key in [curses.KEY_BACKSPACE, 127, 8]:
                if len(query) > 0:
                    query = query[:-1]
            elif 32 <= key <= 126:
                query += chr(key)

        curses.curs_set(0)  # Hide cursor
        self.stdscr.timeout(200)
        visible = self.filter_by_status(self.all_jobs_data, self.selected_statuses)
        visible = self.filter_by_queue(visible)
        self.jobs_data = self.sort_jobs(
            self.apply_filter(visible, self.search_query)
        )
        if self.selected_job >= len(self.jobs_data):
            self.selected_job = max(0, len(self.jobs_data) - 1)

    def run(self):
        """Main application loop."""
        curses.curs_set(0)  # Hide cursor
        # Type out the header suffix in parallel; the fetch/render loop starts
        # immediately and is never blocked by the animation.
        threading.Thread(target=self.animate_header, daemon=True).start()
        self.stdscr.nodelay(False)
        self.stdscr.timeout(200)

        # Paint an initial frame (header, empty table, "fetching" bars, footer)
        # right away so the user isn't left staring at a black screen while the
        # blocking allocation resolve and first fetch pipeline run below.
        self.draw_main_screen()

        # Resolve the current allocation without blocking the UI thread: the
        # allocations list is fetched on a background thread and the name is
        # filled in (see the in-loop resolution below) as soon as it lands.
        # Blocking here froze the whole UI on startup — the initial frame was
        # painted but no input was processed, so tabs could not be switched
        # until the (potentially slow) network fetches returned.
        self.allocation_name = self.current_allocation_name(block=False)

        while True:
            try:
                response = list_jobs(
                    api_key=cfg.workspace_api_key,
                    workspace_id=cfg.workspace_id,
                    region=cfg.region,
                    allocation_name=self.allocation_name,
                    status=[],
                )
            except Exception as exc:
                response = None
                self.jobs_error = str(exc)
            if response is not None:
                jobs, error = jobs_from_list_response(response)
                if error:
                    self.jobs_error = error
                else:
                    self.jobs_error = None
                    self.all_jobs_data = jobs

            try:
                gpu_util_by_job = get_job_gpu_utilization(self.all_jobs_data) or {}
                self.enrich_jobs_with_gpu_util(self.all_jobs_data, gpu_util_by_job)
            except Exception as exc:
                logging.warning("monitoring refresh failed: %s", exc)
            enrich_job_priorities(self.all_jobs_data)
            apply_display_status(self.all_jobs_data)
            self.update_known_queues(self.all_jobs_data)
            visible_jobs = self.filter_by_status(
                self.all_jobs_data,
                self.selected_statuses,
            )
            visible_jobs = self.filter_by_queue(visible_jobs)
            self.jobs_data = self.sort_jobs(
                self.apply_filter(visible_jobs, self.search_query)
            )

            # Adjust selected_job if out of bounds
            if self.selected_job >= len(self.jobs_data):
                self.selected_job = max(0, len(self.jobs_data) - 1)

            if self.allocation_name is None:
                try:
                    self.allocation_name = self.current_allocation_name(block=False)
                except Exception as exc:
                    self.jobs_error = str(exc)

            try:
                alloc_status = allocations.get_allocation_status()
                gpu = (alloc_status or {}).get("gpu") or {}
                if "all" in gpu and "current" in gpu:
                    self.gpu_total = int(gpu["all"])
                    self.gpu_used = int(gpu["current"])
            except (TypeError, ValueError) as exc:
                logging.warning("invalid allocation status: %s", exc)

            if getattr(cfg, "queue_name", None):
                try:
                    occupancy = nodes.get_queue_occupancy()
                    if occupancy is not None:
                        self.queue_occupancy = occupancy
                except Exception as exc:
                    logging.warning("queue occupancy refresh failed: %s", exc)

            self.draw_main_screen()

            key = self.stdscr.getch()

            if key == 27:
                if self.search_query:
                    self.search_query = ""
            elif key == 3:  # Ctrl+C
                break
            elif key == curses.KEY_UP and self.selected_job > 0:
                self.prev_selected = self.selected_job
                self.selected_job -= 1
            elif key == curses.KEY_DOWN and self.selected_job < len(self.jobs_data) - 1:
                self.prev_selected = self.selected_job
                self.selected_job += 1
            elif key == curses.KEY_MOUSE:
                event = mouse_event()
                direction = wheel_direction(event)
                if direction < 0 and self.selected_job > 0:
                    self.prev_selected = self.selected_job
                    self.selected_job -= 1
                elif direction > 0 and self.selected_job < len(self.jobs_data) - 1:
                    self.prev_selected = self.selected_job
                    self.selected_job += 1
                elif (
                    direction == 0
                    and event is not None
                    and is_left_click(event[2])
                ):
                    click_x, click_y = event[0], event[1]
                    height, width = self.stdscr.getmaxyx()
                    if click_y == height - 1:
                        # Footer row: tabs switch views, hints dispatch the
                        # equivalent keypress through the normal handling.
                        dest = tab_at(click_x, width)
                        if dest and dest != "jobs":
                            if self._switch_view(dest) == "quit":
                                break
                        elif dest is None:
                            action = hint_at(self.footer_hint_spans, click_x)
                            if action is not None:
                                curses.ungetch(FOOTER_HINT_KEYS[action])
                    else:
                        self.copy_job_name_at(click_x, click_y)
            elif key in (ord("\n"), curses.KEY_ENTER) and self.jobs_data:
                job_name = self.jobs_data[self.selected_job].get("job_name")
                if job_name:
                    self._schedule_job_nodes_fetch(job_name)

                def nodes_state(name=job_name):
                    with self.job_nodes_lock:
                        return dict(self.job_nodes_cache.get(name) or {})

                show_action_menu(
                    self.jobs_data,
                    self.selected_job,
                    self.stdscr,
                    nodes_state=nodes_state,
                )
                self.stdscr.nodelay(False)
                self.stdscr.timeout(200)
            elif key in (ord("n"), ord("N")):
                self.toggle_job_nodes()
            elif key in (ord("s"), ord("S")):
                self.open_sort_menu()
            elif key in (ord("c"), ord("C")):
                self.open_columns_menu()
            elif key == ord("/"):
                self.handle_search()
            elif key == ord("Q") and tab_enabled("queue"):
                if self._switch_view("queue") == "quit":
                    break
            elif (dest := tab_for_number(key)) and dest != "jobs":
                if self._switch_view(dest) == "quit":
                    break
            elif key == ord("\t"):
                self.open_filter_menu()
                self.stdscr.nodelay(False)
                self.stdscr.timeout(200)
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


def main(stdscr):
    """Main function to run the job monitor."""
    if not cfg.region or not cfg.allocation_id or not getattr(cfg, "queue_name", None):
        setup_colors()
    if not _prompt_startup_selection(stdscr):
        return

    enable_mouse()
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
    except Exception as exc:
        logging.exception("fatal error")
        print(f"MTOP error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main_wrapper()
