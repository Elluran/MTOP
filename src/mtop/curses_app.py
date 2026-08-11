#!/usr/bin/env python3

import curses
import logging
import os
import sys
import threading
from contextlib import suppress

from mtop.clipboard import copy_to_clipboard
from mtop.cloud import allocations, nodes
from mtop.cloud.jobs import JOB_STATUSES
from mtop.job_filters import (
    NO_SORT,
    SORT_KEYS,
    all_statuses_selected,
    apply_search,
    cycle_sort,
    filter_by_queue,
    filter_by_status,
    ordered_statuses,
    resolve_selected_statuses,
    resolve_sort,
    sort_jobs,
    visible_queues,
)
from mtop.job_state import JobState
from mtop.ui.action_menu import show_action_menu
from mtop.ui.constants import (
    COLOR_ORANGE,
    KEY_CTRL_C,
    KEY_ENTER_CHARS,
    KEY_ESC,
    PAIR_ERROR,
    PAIR_HEADER,
    PAIR_INFO,
    PAIR_NORMAL,
    PAIR_RUNNING,
    PAIR_SELECTED,
    PAIR_SUCCESS,
    PAIR_WARNING,
)
from mtop.ui.draw_utils import restore_poll_mode
from mtop.ui.free_nodes_screen import show_free_nodes_screen
from mtop.ui.job_list import available_columns, resolve_columns
from mtop.ui.main_screen import MainFrame, MainScreen
from mtop.ui.mouse import enable_mouse, is_left_click, mouse_event, wheel_direction
from mtop.ui.notifications import show_notification
from mtop.ui.resource_screen import show_resource_screen
from mtop.ui.settings_screen import SettingsContext, show_settings_screen
from mtop.ui.status_filter_menu import show_filter_menu
from mtop.ui.tabs import tab_at, tab_enabled, tab_for_number
from mtop.ui.tags_screen import show_tags_screen
from mtop.ui.workspace_menu import WORKSPACES, show_workspace_menu
from mtop.version_check import notify_if_outdated

from .config import CREDS_MISSING_MSG
from .config import config as cfg

logging.basicConfig(filename="debug.log", level=logging.INFO)

# Footer hint actions mapped to the keypress that triggers them, so a mouse
# click on a hint can be dispatched through the normal key handling.
NO_SORT_LABEL = "None"

# How long the "a newer version is on master" footer notice stays up.
UPDATE_NOTICE_SECONDS = 5.0

FOOTER_HINT_KEYS = {
    "filter": ord("\t"),
    "search": ord("/"),
    "sort": ord("S"),
    "columns": ord("C"),
}


def setup_colors():
    """Initialize the shared color pairs used across the UI."""
    curses.start_color()
    curses.init_pair(PAIR_SELECTED, curses.COLOR_WHITE, curses.COLOR_BLUE)
    curses.init_pair(PAIR_NORMAL, curses.COLOR_WHITE, curses.COLOR_BLACK)
    curses.init_pair(PAIR_HEADER, curses.COLOR_YELLOW, curses.COLOR_BLACK)
    curses.init_pair(PAIR_SUCCESS, curses.COLOR_GREEN, curses.COLOR_BLACK)
    curses.init_pair(PAIR_ERROR, curses.COLOR_RED, curses.COLOR_BLACK)
    curses.init_pair(PAIR_INFO, curses.COLOR_CYAN, curses.COLOR_BLACK)
    curses.init_pair(PAIR_RUNNING, curses.COLOR_BLUE, curses.COLOR_BLACK)
    with suppress(curses.error, TypeError):
        orange = COLOR_ORANGE if curses.COLORS >= 256 else curses.COLOR_YELLOW
        curses.init_pair(PAIR_WARNING, orange, curses.COLOR_BLACK)


class JobMonitor:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.selected_job = 0
        setup_colors()
        self.search_query = ""
        self.status_options = [s for s in JOB_STATUSES if s != "ALL"]
        self.selected_statuses = resolve_selected_statuses(
            getattr(cfg, "statuses", None), self.status_options
        )
        # Queues are discovered from live job data; we persist the queues the
        # user has hidden so new queues are shown by default.
        self.hidden_queues = set(getattr(cfg, "hidden_queues", None) or [])
        # Everything fetched from the API (jobs, allocation name, GPU numbers,
        # per-job nodes) lives here; this class only filters and draws it.
        self.state = JobState()
        self.jobs_data = []
        self.expanded_job_names = set()
        # Sort column/direction persisted from the "S" sort modal; defaults to
        # Created descending (newest jobs first).
        self.sort_column, self.sort_descending = resolve_sort(
            getattr(cfg, "sort_column", None), getattr(cfg, "sort_descending", None)
        )
        # Visible job-table columns persisted from the "C" columns modal;
        # defaults to all columns. Also limits the "S" sort menu variants.
        self.visible_columns = resolve_columns(getattr(cfg, "columns", None))
        # Owns the curses windows, the render lock and the click hit-testing
        # geometry; fed a MainFrame snapshot per draw (see draw_main_screen).
        self.screen = MainScreen(stdscr)

    def ordered_statuses(self):
        """Selected statuses in the canonical JOB_STATUSES order."""
        return ordered_statuses(self.status_options, self.selected_statuses)

    def visible_queues(self):
        return visible_queues(self.state.known_queues, self.hidden_queues)

    def filter_label(self):
        parts = []
        if all_statuses_selected(self.status_options, self.selected_statuses):
            parts.append("ALL")
        elif not self.selected_statuses:
            parts.append("NONE")
        else:
            parts.append(",".join(self.ordered_statuses()))
        if self.hidden_queues:
            parts.append("queues:" + ",".join(self.visible_queues()))
        return " ".join(parts)

    def _visible_jobs(self, query=None):
        """Run the status/queue/search filters over all_jobs_data, sort the
        result into jobs_data, and clamp the selection into range.

        ``query`` overrides the committed search query (the search prompt
        live-filters with its tentative input).
        """
        visible = filter_by_status(
            self.state.all_jobs_data, self.selected_statuses, self.status_options
        )
        visible = filter_by_queue(visible, self.hidden_queues)
        self.jobs_data = self.sort_jobs(
            apply_search(visible, self.search_query if query is None else query)
        )
        self.selected_job = min(self.selected_job, max(0, len(self.jobs_data) - 1))
        return self.jobs_data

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
            ("Queues", self.state.known_queues),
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
                queue for queue in self.state.known_queues if queue not in visible
            }
            self._visible_jobs()
            self.draw_main_screen(flush=False)

        result = show_filter_menu(
            self.stdscr,
            sections,
            selected,
            radio_sections={2},
            on_change=apply_live_filter
        )
        apply_live_filter(result)
        # Allocation applies only on close: it resets caches and is not live.

        saved = {
            "statuses": self.ordered_statuses(),
            "hidden_queues": sorted(self.hidden_queues),
        }

        chosen_alloc = next((item for (sec, item) in result if sec == 2), None)
        chosen = alloc_by_name.get(chosen_alloc)
        saved_scope = self._resolve_allocation_change(chosen) if chosen else None
        if saved_scope is not None:
            saved.update(saved_scope)
            self.state.allocation_name = chosen_alloc
            self._reset_scope_caches()

        cfg.save(**saved)
        restore_poll_mode(self.stdscr)

    def _resolve_allocation_change(self, chosen):
        """Build the config updates for switching to allocation ``chosen``.

        Prompts for a queue when the current one doesn't exist in the new
        allocation. Returns a dict with allocation_id/region/queue_name
        updates, or None when the change was aborted or is a no-op.
        Does not persist anything or touch input modes — the caller does.
        """
        if chosen.get("id") == cfg.allocation_id:
            return None
        saved = {"allocation_id": chosen["id"]}
        # Jobs are scoped by region + allocation name, so follow the
        # allocation's region too (allocations may live in SR006/SR008/...).
        if chosen.get("region_key"):
            saved["region"] = chosen["region_key"]
        try:
            queue_names = nodes.queues_with_nodes(chosen["id"])
        except Exception:
            queue_names = []
        if not queue_names:
            show_notification(self.stdscr, "No queues available for allocation")
            return None
        current_queue = getattr(cfg, "queue_name", None)
        if current_queue not in queue_names:
            chosen_queue = show_workspace_menu(
                self.stdscr, queue_names, title="Select a queue"
            )
            if not chosen_queue:
                return None
            saved["queue_name"] = chosen_queue
        return saved

    def _reset_scope_caches(self):
        """Drop cached data and the view state that points into it."""
        self.state.reset_scope_caches()
        self.expanded_job_names.clear()

    def open_settings_view(self):
        """Settings tab. Returns the next tab key or "quit".

        The allocation may be changed there, so the name it resolved to is
        read back from the context.
        """
        ctx = SettingsContext(
            allocation_name=self.state.allocation_name,
            resolve_allocation_change=self._resolve_allocation_change,
            reset_scope_caches=self._reset_scope_caches,
            resolve_allocation_name=lambda: self.state.current_allocation_name(
                block=True
            ),
            screen_lock=self.screen.screen_lock,
            header=self.screen.header,
        )
        try:
            return show_settings_screen(self.stdscr, ctx)
        finally:
            self.state.allocation_name = ctx.allocation_name

    def sort_jobs(self, jobs):
        return sort_jobs(jobs, self.sort_column, self.sort_descending)

    def open_sort_menu(self):
        """Open the sort modal: column (radio) + direction (radio), persisted.

        Only the currently visible columns (see the "C" columns modal) are
        offered as sort variants, plus "None" for the unsorted state a third
        click on a column header also produces.
        """
        sections = [
            ("Sort by", [NO_SORT_LABEL, *self.visible_columns]),
            ("Direction", ["Ascending", "Descending"]),
        ]

        def current_selection():
            direction = "Descending" if self.sort_descending else "Ascending"
            return {(0, self.sort_column or NO_SORT_LABEL), (1, direction)}

        def apply_live(selection):
            column = next((item for (sec, item) in selection if sec == 0), None)
            direction = next((item for (sec, item) in selection if sec == 1), None)
            if column == NO_SORT_LABEL:
                self.sort_column = NO_SORT
            elif column in SORT_KEYS:
                self.sort_column = column
            if direction:
                self.sort_descending = direction == "Descending"
            # Re-filters from scratch: turning sorting off has to restore the
            # API order, which re-sorting the already sorted list cannot do.
            self._visible_jobs()
            self.draw_main_screen(flush=False)

        result = show_filter_menu(
            self.stdscr,
            sections,
            current_selection(),
            radio_sections={0, 1},
            on_change=apply_live,
            modal_title="Sort"
        )
        apply_live(result)
        cfg.save(
            sort_column=self.sort_column,
            sort_descending=self.sort_descending
        )
        restore_poll_mode(self.stdscr)

    def open_columns_menu(self):
        """Open the columns modal: multi-select of job-table columns.

        The table re-renders live while the menu is open, and the choice is
        persisted to config.toml (``columns``). An empty selection is ignored
        so at least one column always stays visible.
        """
        columns = available_columns()
        sections = [("Columns", columns)]
        selected = {(0, c) for c in self.visible_columns}

        def apply_live(selection):
            chosen = {item for (sec, item) in selection if sec == 0}
            if not chosen:
                return
            self.visible_columns = [c for c in columns if c in chosen]
            self.draw_main_screen(flush=False)

        result = show_filter_menu(
            self.stdscr,
            sections,
            selected,
            on_change=apply_live,
            modal_title="Columns"
        )
        apply_live(result)
        cfg.save(columns=list(self.visible_columns))
        restore_poll_mode(self.stdscr)

    def _allowed_queues(self):
        """Queues to scope a tab view to: the ones visible on the Jobs tab."""
        allowed_queues = set(self.visible_queues())
        if not self.state.known_queues and getattr(cfg, "queue_name", None):
            allowed_queues.add(cfg.queue_name)
        return allowed_queues

    def open_resource_view(self, mode):
        """Nodes/Jupyter tab. Returns the next tab key or "quit"."""
        return show_resource_screen(
            self.stdscr,
            mode,
            self.state.allocation_name,
            self._allowed_queues(),
            self.state.job_labels(),
            header=self.screen.header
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
            allocation_name=self.state.allocation_name,
            job_labels=self.state.job_labels(),
            header=self.screen.header
        )

    def open_tags_view(self):
        """Tags tab: GPUs of running jobs grouped by description #tag.

        The queue filter is initialized from the queues visible on the Jobs
        tab. Returns the next tab key or "quit".
        """
        return show_tags_screen(
            self.stdscr,
            self.state.allocation_name,
            initial_queues=self._allowed_queues(),
            header=self.screen.header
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
        restore_poll_mode(self.stdscr)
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
        self.state.schedule_job_nodes_fetch(job_name)

    def draw_main_screen(self, flush=True):
        """Snapshot the current view state and hand it to the renderer."""
        self.screen.draw(
            MainFrame(
                jobs=self.jobs_data,
                selected_job=self.selected_job,
                expanded_job_names=self.expanded_job_names,
                node_states=self.state.nodes_states(self.expanded_job_names),
                columns=self.visible_columns,
                sort_column=self.sort_column,
                sort_descending=self.sort_descending,
                filter_label=self.filter_label(),
                search_query=self.search_query,
                allocation_name=self.state.allocation_name,
                jobs_error=self.state.jobs_error,
                gpu_used=self.state.gpu_used,
                gpu_total=self.state.gpu_total,
                queue_occupancy=self.state.queue_occupancy,
            ),
            flush=flush
        )

    def sort_by_column_at(self, x, y):
        """Cycle the sort state of the column header clicked at (x, y).

        Returns True when the click hit a header. The cycle is
        ascending → descending → unsorted, and is persisted like the "S" modal.
        """
        header = self.screen.column_header_at(x, y)
        if header is None or header not in SORT_KEYS:
            return False
        self.sort_column, self.sort_descending = cycle_sort(
            self.sort_column, self.sort_descending, header
        )
        cfg.save(
            sort_column=self.sort_column, sort_descending=self.sort_descending
        )
        self._visible_jobs()
        self.draw_main_screen()
        return True

    def open_action_menu(self):
        """Open the per-job action menu for the selected job."""
        if not self.jobs_data:
            return
        job_name = self.jobs_data[self.selected_job].get("job_name")
        if job_name:
            self.state.schedule_job_nodes_fetch(job_name)

        def nodes_state(name=job_name):
            return self.state.nodes_state(name)

        show_action_menu(
            self.jobs_data,
            self.selected_job,
            self.stdscr,
            nodes_state=nodes_state
        )
        restore_poll_mode(self.stdscr)

    def click_job_row_at(self, x, y):
        """Select the job row under a click; clicking the selected one opens it.

        A click on the Job Name cell also copies the name (click-to-copy).
        """
        job_idx = self.screen.job_row_at(x, y)
        if job_idx is None:
            return
        was_selected = job_idx == self.selected_job
        self.selected_job = job_idx
        self.copy_job_name_at(x, y)
        if was_selected:
            self.open_action_menu()
        else:
            self.draw_main_screen()

    def copy_job_name_at(self, x, y):
        """Copy the job name under a left-click at screen coords (x, y).

        Leaves redrawing (which shows the notice) to the caller.
        """
        job_name = self.screen.job_name_at(x, y)
        if not job_name:
            return
        if copy_to_clipboard(str(job_name)):
            self.screen.set_notice(f"Copied: {job_name}")
        else:
            self.screen.set_notice("Copy failed: no clipboard terminal")

    def handle_search(self):
        """Handle search input."""
        curses.curs_set(1)  # Show cursor
        self.stdscr.nodelay(False)
        self.stdscr.timeout(-1)

        query = self.search_query

        while True:
            # Live update
            self._visible_jobs(query=query)
            self.draw_main_screen()

            self.screen.draw_search_prompt(query)

            key = self.stdscr.getch()

            if key in [curses.KEY_ENTER, *KEY_ENTER_CHARS, curses.KEY_DOWN, curses.KEY_UP]:
                self.search_query = query
                break
            elif key == KEY_ESC:  # ESC
                # Cancel search change
                break
            elif key == KEY_CTRL_C:
                break
            elif key in [curses.KEY_BACKSPACE, 127, 8]:
                if len(query) > 0:
                    query = query[:-1]
            elif 32 <= key <= 126:
                query += chr(key)

        curses.curs_set(0)  # Hide cursor
        restore_poll_mode(self.stdscr)
        self._visible_jobs()

    def run(self):
        """Main application loop."""
        curses.curs_set(0)  # Hide cursor
        # Type out the header suffix in parallel; the fetch/render loop starts
        # immediately and is never blocked by the animation.
        animation = threading.Thread(target=self.screen.animate_header, daemon=True)
        animation.start()
        # Also off the UI thread: the footer notice appears whenever the
        # GitHub fetch returns, and never delays the first frame.
        notify_if_outdated(self.screen, seconds=UPDATE_NOTICE_SECONDS)
        restore_poll_mode(self.stdscr)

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
        self.state.allocation_name = self.state.current_allocation_name()

        try:
            self._main_loop()
        finally:
            # Stop the startup animation before curses teardown; otherwise a
            # quit within the ~2.4s animation window lets the thread draw to a
            # destroyed screen.
            self.screen.header_animation_stop = True
            animation.join(timeout=0.5)

    def _main_loop(self):
        while True:
            self.state.refresh()
            self._visible_jobs()
            self.draw_main_screen()

            key = self.stdscr.getch()

            if key == KEY_ESC:
                if self.search_query:
                    self.search_query = ""
            elif key == KEY_CTRL_C:
                break
            elif key == curses.KEY_UP and self.selected_job > 0:
                self.selected_job -= 1
            elif key == curses.KEY_DOWN and self.selected_job < len(self.jobs_data) - 1:
                self.selected_job += 1
            elif key == curses.KEY_MOUSE:
                event = mouse_event()
                direction = wheel_direction(event)
                if direction < 0 and self.selected_job > 0:
                    self.selected_job -= 1
                elif direction > 0 and self.selected_job < len(self.jobs_data) - 1:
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
                            action = self.screen.hint_action_at(click_x)
                            if action is not None:
                                curses.ungetch(FOOTER_HINT_KEYS[action])
                    elif not self.sort_by_column_at(click_x, click_y):
                        self.click_job_row_at(click_x, click_y)
            elif key in (ord("\n"), curses.KEY_ENTER):
                self.open_action_menu()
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
                restore_poll_mode(self.stdscr)
            elif key == curses.KEY_RESIZE:
                self.screen.resize()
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

    # Allocations and queues exist only on the public API; in gateway mode the
    # region (which the gateway job list needs) is the whole scope.
    if cfg.use_gateway:
        return True

    if not cfg.allocation_id:
        allocs = allocations.allocations_for_workspace()
        alloc_names = sorted(a.get("name") for a in allocs if a.get("name"))
        if not alloc_names:
            show_notification(
                stdscr,
                "No allocations available for this workspace."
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
                "No queues with nodes available for this allocation."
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
    needs_scope = not cfg.region or (
        not cfg.use_gateway
        and (not cfg.allocation_id or not getattr(cfg, "queue_name", None))
    )
    if needs_scope:
        setup_colors()
    if not _prompt_startup_selection(stdscr):
        return

    enable_mouse()
    app = JobMonitor(stdscr)
    app.run()


def main_wrapper():
    if cfg.creds_missing:
        print(f"Missing credentials: {', '.join(cfg.missing_creds)}", file=sys.stderr)
        print(CREDS_MISSING_MSG, file=sys.stderr)
        sys.exit(1)
    if cfg.use_gateway:
        print(
            f"Missing credentials: {', '.join(cfg.missing_creds)} — running in "
            "gateway mode: jobs, logs, stop and restart only (no allocations, "
            "queues, priorities, GPU numbers or utilization).",
            file=sys.stderr,
        )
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
