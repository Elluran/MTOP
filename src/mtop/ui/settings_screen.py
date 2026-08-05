"""Settings tab: the current scope and UI options as editable fields.

Each field (Workspace, Allocation, Queue, Tabs, Ignore proxy) opens a modal
menu on Enter (or a click) and persists the choice to config.toml. Scope
changes (workspace/allocation/queue/proxy) invalidate the cached cloud data,
which the owning app does through the ``SettingsContext`` callbacks — this
module knows nothing about the job list.
"""
from __future__ import annotations

import curses
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Callable

from mtop.cloud import allocations, nodes
from mtop.config import config as cfg
from mtop.ui.constants import (
    KEY_CTRL_C,
    KEY_ESC,
    PAIR_HEADER,
    PAIR_INFO,
    PAIR_NORMAL,
    PAIR_SELECTED,
)
from mtop.ui.draw_utils import safe_addstr
from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction
from mtop.ui.notifications import show_notification
from mtop.ui.status_filter_menu import show_filter_menu
from mtop.ui.tabs import (
    ALWAYS_ENABLED,
    TAB_DEFS,
    available_tab_defs,
    draw_tabs,
    enabled_tab_keys,
    tab_at,
    tab_enabled,
    tab_for_number,
)
from mtop.ui.workspace_menu import WORKSPACES, show_workspace_menu

# Row where the first editable field is drawn.
SETTINGS_FIELDS_TOP = 3

FIELDS = ["Workspace", "Allocation", "Queue", "Tabs", "Ignore proxy"]

# Allocations and queues are read from the public API, so they cannot be
# listed — let alone chosen — in gateway mode.
PUBLIC_API_ONLY_FIELDS = ("Allocation", "Queue")


def fields():
    """Editable fields for the current backend, in display order."""
    if getattr(cfg, "use_gateway", False):
        return [name for name in FIELDS if name not in PUBLIC_API_ONLY_FIELDS]
    return list(FIELDS)


@dataclass
class SettingsContext:
    """App state and callbacks the Settings fields need.

    ``allocation_name`` is read for display and written back when the user
    picks another allocation, so the caller must read it after the screen
    returns.
    """

    allocation_name: str | None
    # Builds the config updates for switching to an allocation (prompting for
    # a queue if needed); returns None when aborted or a no-op.
    resolve_allocation_change: Callable[[dict], dict | None]
    reset_scope_caches: Callable[[], None]
    # Resolves the configured allocation's name, blocking on the API.
    resolve_allocation_name: Callable[[], str | None]
    # Serializes curses output with the caller's other drawing threads.
    screen_lock: object = field(default_factory=nullcontext)


def _restore_blocking_input(stdscr):
    """Modals leave their own input mode behind; go back to blocking reads."""
    stdscr.nodelay(False)
    stdscr.timeout(-1)


def _draw_screen(stdscr, ctx, selected):
    """Draw the field list with the current values and the tab panel."""
    with ctx.screen_lock:
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        safe_addstr(
            stdscr, 0, 0, "Settings"[: max(0, width - 1)],
            curses.color_pair(PAIR_HEADER) | curses.A_BOLD,
        )
        safe_addstr(stdscr, 1, 0, "─" * max(0, width - 1), curses.color_pair(PAIR_HEADER))
        enabled = set(enabled_tab_keys())
        values = {
            "Workspace": cfg.region or "—",
            "Allocation": ctx.allocation_name or "—",
            "Queue": getattr(cfg, "queue_name", None) or "—",
            "Tabs": ", ".join(
                label for key, label in TAB_DEFS if key in enabled
            ),
            "Ignore proxy": "Yes" if getattr(cfg, "ignore_proxy", False) else "No",
        }
        names = fields()
        label_w = max(len(name) for name in names)
        start_row = SETTINGS_FIELDS_TOP
        for i, name in enumerate(names):
            attr = curses.color_pair(PAIR_SELECTED) if i == selected else curses.color_pair(PAIR_NORMAL)
            text = f"  {name.ljust(label_w)} : {values.get(name, '—')}"
            safe_addstr(stdscr, start_row + i, 1, text.ljust(max(0, width - 2))[: max(0, width - 2)], attr)

        row = height - 1
        tabs_end = draw_tabs(stdscr, row, active="settings")
        hint = "↑↓ select · Enter change · Esc back · Ctrl+C quit"
        hint_x = tabs_end + 2
        if hint_x < width - 1:
            safe_addstr(stdscr, row, hint_x, hint[: max(0, width - 1 - hint_x)], curses.color_pair(PAIR_INFO))
        stdscr.noutrefresh()
        curses.doupdate()


def _edit_workspace_field(stdscr, ctx):
    """Modal single-select for the workspace (region)."""
    chosen = show_workspace_menu(stdscr, WORKSPACES, title="Select a workspace")
    _restore_blocking_input(stdscr)
    if not chosen or chosen == cfg.region:
        return
    cfg.save(region=chosen)
    ctx.reset_scope_caches()
    try:
        ctx.allocation_name = ctx.resolve_allocation_name()
    except Exception as exc:
        ctx.allocation_name = None
        show_notification(stdscr, f"Failed to resolve allocation: {exc}")


def _edit_allocation_field(stdscr, ctx):
    """Modal single-select for the allocation, scoping the whole app."""
    try:
        allocs = allocations.allocations_for_workspace()
    except Exception as exc:
        show_notification(stdscr, f"Failed to load allocations: {exc}")
        return
    alloc_by_name = {a.get("name"): a for a in allocs if a.get("name")}
    names = sorted(alloc_by_name)
    if not names:
        show_notification(stdscr, "No allocations available for workspace")
        return
    chosen_name = show_workspace_menu(stdscr, names, title="Select an allocation")
    _restore_blocking_input(stdscr)
    if not chosen_name:
        return
    saved = ctx.resolve_allocation_change(alloc_by_name[chosen_name])
    # The queue prompt inside may have run; restore blocking input mode.
    _restore_blocking_input(stdscr)
    if saved is None:
        return
    cfg.save(**saved)
    ctx.allocation_name = chosen_name
    ctx.reset_scope_caches()


def _edit_queue_field(stdscr, ctx):
    """Modal single-select for the queue owning at least one node."""
    try:
        queue_names = nodes.queues_with_nodes(cfg.allocation_id)
    except Exception as exc:
        show_notification(stdscr, f"Failed to load queues: {exc}")
        return
    if not queue_names:
        show_notification(stdscr, "No queues with nodes for allocation")
        return
    chosen = show_workspace_menu(stdscr, queue_names, title="Select a queue")
    _restore_blocking_input(stdscr)
    if not chosen or chosen == getattr(cfg, "queue_name", None):
        return
    cfg.save(queue_name=chosen)
    ctx.reset_scope_caches()


def _edit_ignore_proxy_field(stdscr, ctx):
    """Modal single-select toggling the http_proxy/https_proxy bypass."""
    chosen = show_workspace_menu(
        stdscr, ["No", "Yes"], title="Ignore http_proxy/https_proxy"
    )
    _restore_blocking_input(stdscr)
    if not chosen:
        return
    ignore = chosen == "Yes"
    if ignore == bool(getattr(cfg, "ignore_proxy", False)):
        return
    cfg.save(ignore_proxy=ignore)
    # Cached responses were fetched through the other proxy setting.
    ctx.reset_scope_caches()


def _edit_tabs_field(stdscr, ctx):
    """Modal multi-select for the enabled bottom-panel tabs.

    Settings is not among the options and always stays enabled (it is the
    only way back to this modal). Jobs can be disabled: its tab and number
    shortcut disappear, though the main screen still shows jobs. The choice
    is persisted to config.toml (``tabs``) and tab numbers adapt to the
    enabled set on the next redraw.
    """
    selectable = [td for td in available_tab_defs() if td[0] not in ALWAYS_ENABLED]
    labels = dict(selectable)
    items = [label for _, label in selectable]
    enabled = set(enabled_tab_keys())
    selected = {(0, labels[key]) for key, _ in selectable if key in enabled}
    result = show_filter_menu(
        stdscr,
        [("Tabs", items)],
        selected,
        modal_title="Tabs"
    )
    chosen = {item for (sec, item) in result if sec == 0}
    tabs = [key for key, label in selectable if label in chosen]
    tabs += [key for key in ALWAYS_ENABLED if key not in tabs]
    cfg.save(tabs=tabs)
    _restore_blocking_input(stdscr)


def _run_editor(stdscr, ctx, name):
    if name == "Workspace":
        _edit_workspace_field(stdscr, ctx)
    elif name == "Allocation":
        _edit_allocation_field(stdscr, ctx)
    elif name == "Queue":
        _edit_queue_field(stdscr, ctx)
    elif name == "Tabs":
        _edit_tabs_field(stdscr, ctx)
    else:
        _edit_ignore_proxy_field(stdscr, ctx)


def show_settings_screen(stdscr, ctx):
    """Show the Settings tab until the user leaves it.

    Fields are editable via a modal opened with Enter or a click; scope
    changes are applied through ``ctx``. Returns the key of the tab to
    switch to ("jobs", "queue", "jupyter", "nodes", "tags") or "quit".
    """
    _restore_blocking_input(stdscr)
    selected = 0
    while True:
        names = fields()
        selected = min(selected, len(names) - 1)
        _draw_screen(stdscr, ctx, selected)
        key = stdscr.getch()
        if key == KEY_CTRL_C:
            return "quit"
        if key == KEY_ESC:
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
            selected = (selected - 1) % len(names)
        elif key == curses.KEY_DOWN:
            selected = (selected + 1) % len(names)
        elif key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction:
                selected = (selected + direction) % len(names)
            elif event is not None and is_left_click(event[2]):
                click_x, click_y = event[0], event[1]
                height, width = stdscr.getmaxyx()
                if click_y == height - 1:
                    dest = tab_at(click_x, width)
                    if dest and dest != "settings":
                        return dest
                else:
                    index = click_y - SETTINGS_FIELDS_TOP
                    if 0 <= index < len(names):
                        selected = index
                        edit_field = names[index]
        elif key in (ord("\n"), curses.KEY_ENTER):
            edit_field = names[selected]
        if edit_field:
            _run_editor(stdscr, ctx, edit_field)
            _restore_blocking_input(stdscr)
