"""Integration driver: run MTOP views with a stubbed cloud layer.

Used by tests/itest/run_itest.py: the view under test (selected via
MTOP_TEST_MODE) runs on a pty, mouse input is injected from the pty master
side, and outcomes (switched views, opened menus, decoded mouse events) are
recorded to JSON (MTOP_TEST_OUT) for the runner to assert on.

The cloud layer is fully stubbed — nothing touches the network or real jobs.
Must be run from the repo root so config.toml resolves.
"""
import json
import os
import tempfile

os.environ.setdefault("ESCDELAY", "25")

import curses

MODE = os.environ.get("MTOP_TEST_MODE", "main")
OUT = os.environ.get(
    "MTOP_TEST_OUT",
    os.path.join(tempfile.gettempdir(), f"mtop_itest_{MODE}.json"),
)

recorded = {"switch": [], "menus": [], "result": None}

import mtop.curses_app as app_mod
import mtop.job_state as state_mod
from mtop.config import config as cfg


def _demo_job(index):
    return {
        "job_name": f"demo-job-{index}",
        "status": "Running",
        "job_desc": "demo",
        # Distinct creation times so the sort (whatever config.toml asks for)
        # puts the rows in a deterministic order.
        "created_dt": f"2026-07-2{7 - index} 00:00:00",
        "gpu_count": 8,
        "try_count": 3,
        "instance_type": "1xh100",
        "duration": "10s",
        "queue_name": cfg.queue_name,
    }


# --- stub the cloud layer so nothing touches the network ---
# The fetching lives in mtop.job_state, so the function stubs go there; the
# allocations/nodes stubs below patch the shared module objects themselves.
# Two jobs, because the click-to-select checks need a row that is *not* the
# one selected on startup.
state_mod.list_jobs = lambda **kw: {"jobs": [_demo_job(1), _demo_job(2)]}
state_mod.get_job_gpu_utilization = lambda jobs: {}
state_mod.is_gpu_util_loading = lambda: False
state_mod.enrich_job_priorities = lambda jobs: None
state_mod.apply_display_status = lambda jobs: None
app_mod.allocations.list_allocations = lambda: [
    {"id": cfg.allocation_id, "name": "test-alloc"}
]
app_mod.allocations.get_allocation_status = lambda: None
app_mod.nodes.get_queue_occupancy = lambda: None
# The update check hits GitHub, and its footer notice would hide the clickable
# hints for its first few seconds.
app_mod.notify_if_outdated = lambda screen, seconds=0: None


def _record_switch(self, target):
    recorded["switch"].append(target)
    return "jobs"


def _recorder(name):
    def fn(self):
        recorded["menus"].append(name)

    return fn


def _recorder2(name):
    """Recorder for the module-level Settings field editors (stdscr, ctx)."""

    def fn(stdscr, ctx):
        recorded["menus"].append(name)

    return fn


def _instrument_mouse(*modules):
    """Record every mouse event decoded by the view under test."""
    recorded["mouse"] = []

    def instrument(module):
        original = module.mouse_event

        def wrapper(*args, **kwargs):
            event = original(*args, **kwargs)
            if event is not None:
                recorded["mouse"].append(list(event))
            return event

        module.mouse_event = wrapper

    for module in modules or (app_mod,):
        instrument(module)


def _setup_colors():
    curses.start_color()
    for i in range(1, 8):
        curses.init_pair(i, curses.COLOR_WHITE, curses.COLOR_BLACK)


def main_view(stdscr):
    _instrument_mouse()
    app_mod.JobMonitor._switch_view = _record_switch
    for name in (
        "open_filter_menu",
        "open_sort_menu",
        "open_columns_menu",
        "open_action_menu",
        "handle_search",
    ):
        setattr(app_mod.JobMonitor, name, _recorder(name))
    app_mod.enable_mouse()
    app_mod.JobMonitor(stdscr).run()


def settings_view(stdscr):
    from mtop.ui import settings_screen

    _instrument_mouse(settings_screen)
    for name in (
        "_edit_workspace_field",
        "_edit_allocation_field",
        "_edit_queue_field",
        "_edit_tabs_field",
    ):
        setattr(settings_screen, name, _recorder2(name))
    app_mod.enable_mouse()
    recorded["result"] = app_mod.JobMonitor(stdscr).open_settings_view()


def filter_menu(stdscr):
    from mtop.ui.status_filter_menu import show_filter_menu

    _setup_colors()
    app_mod.enable_mouse()
    result = show_filter_menu(
        stdscr,
        [("Statuses", ["Running", "Failed", "Pending"])],
        {(0, "Running")},
    )
    recorded["result"] = sorted(result)


def action_menu(stdscr):
    from mtop.ui.action_menu import show_action_menu

    _setup_colors()
    app_mod.enable_mouse()
    job = {
        "job_name": "demo-job-1",
        "status": "Running",
        "job_desc": "demo",
        "gpu_count": 8,
        "queue_name": "q",
    }
    show_action_menu([job], 0, stdscr)
    recorded["result"] = "returned"


def confirm(stdscr):
    from mtop.ui.action_menu import show_confirmation_dialog

    _setup_colors()
    app_mod.enable_mouse()
    recorded["result"] = show_confirmation_dialog(stdscr, "demo-job-1")


def resource(stdscr):
    from mtop.ui.resource_screen import show_resource_screen

    _setup_colors()
    app_mod.nodes.get_cluster_snapshot = lambda *a, **kw: {
        "nodes": [],
        "jupyter": [],
        "capacity_updated_at": 0,
        "inventory_updated_at": 0,
        "error": None,
    }
    app_mod.enable_mouse()
    recorded["result"] = show_resource_screen(stdscr, "jupyter", "test-alloc")


def freenodes(stdscr):
    from mtop.ui.free_nodes_screen import show_free_nodes_screen

    _setup_colors()
    app_mod.nodes.collect_free_nodes_report = lambda *a, **kw: {
        "gpu_per_node": 8,
        "allocation": "test-alloc",
        "queue": "q",
        "node_count": 0,
        "rows": [],
    }
    app_mod.enable_mouse()
    recorded["result"] = show_free_nodes_screen(stdscr, "q")


def probe(stdscr):
    """Record the first 4 decoded keys (with mouse events) — for debugging."""
    _setup_colors()
    app_mod.enable_mouse()
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    events = []
    for _ in range(4):
        key = stdscr.getch()
        entry = {"key": key}
        if key == curses.KEY_MOUSE:
            try:
                _, x, y, _, bstate = curses.getmouse()
                entry.update(x=x, y=y, bstate=bstate)
            except curses.error:
                entry["mouse"] = "error"
        events.append(entry)
    recorded["result"] = events


MODES = {
    "main": main_view,
    "settings": settings_view,
    "filtermenu": filter_menu,
    "actionmenu": action_menu,
    "confirm": confirm,
    "resource": resource,
    "freenodes": freenodes,
    "probe": probe,
}

curses.wrapper(MODES[MODE])

with open(OUT, "w") as fh:
    json.dump(recorded, fh)
