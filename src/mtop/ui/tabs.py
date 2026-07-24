"""Shared tab panel drawn at the bottom of every view.

The tab order and labels live here so every screen (jobs, queue, jupyter,
nodes, settings) renders the same panel. A view highlights its own key and
returns one of these keys (or ``"quit"``) to ask the caller to switch tabs.

Tabs can be disabled in the Settings tab (persisted as ``tabs`` in
config.toml). Only enabled tabs are drawn, and their number shortcuts adapt
to the enabled set (1..N in display order). Settings always stays enabled
(it is the only way back to the tab configuration); Jobs can be disabled,
which only hides its tab — the main view still shows jobs.
"""
import curses

from mtop.config import config as cfg

# (key, label) in display order; keys double as the destination strings
# returned by the tab views. Numbers are assigned dynamically (see
# enabled_tabs), so labels here carry no digit.
TAB_DEFS = [
    ("jobs", "Jobs"),
    ("queue", "Queue"),
    ("jupyter", "Jupyter"),
    ("nodes", "Nodes"),
    ("settings", "Settings"),
]

# Settings is the only way back to the tab configuration, so it is not
# selectable in the Tabs modal and always stays enabled. Jobs (the main
# screen) can be disabled: its tab and number shortcut disappear, but the
# main view itself still shows jobs.
ALWAYS_ENABLED = ("settings",)


def enabled_tab_keys():
    """Keys of the enabled tabs in display order (settings always on)."""
    saved = getattr(cfg, "tabs", None)
    if saved is None:
        return [key for key, _ in TAB_DEFS]
    saved = set(saved)
    return [
        key
        for key, _ in TAB_DEFS
        if key in saved or key in ALWAYS_ENABLED
    ]


def enabled_tabs():
    """(key, label) pairs for enabled tabs, numbered 1..N in display order."""
    labels = dict(TAB_DEFS)
    return [
        (key, f"{i + 1} {labels[key]}")
        for i, key in enumerate(enabled_tab_keys())
    ]


def tab_enabled(key):
    return key in enabled_tab_keys()


def tab_for_number(key):
    """Map a getch() digit key to a tab key, or None when unassigned.

    Numbers adapt to the enabled tabs: the leftmost drawn tab is 1, the next
    is 2, etc. Digits beyond the enabled set map to nothing.
    """
    if key < 0 or key > 255:
        return None
    ch = chr(key)
    if not ch.isdigit() or ch == "0":
        return None
    keys = enabled_tab_keys()
    number = int(ch)
    if 1 <= number <= len(keys):
        return keys[number - 1]
    return None


def draw_tabs(stdscr, row, active="jobs"):
    """Draw the tab panel at ``row`` starting from the left edge.

    Only the currently active tab is colored; the others are dimmed.
    Returns the x position just after the last drawn tab.
    """
    _, width = stdscr.getmaxyx()
    x = 1
    for key, label in enabled_tabs():
        if x >= width - 1:
            break
        text = f" {label} "[: max(0, width - 1 - x)]
        if not text:
            break
        attr = (
            curses.color_pair(1) | curses.A_BOLD
            if key == active
            else curses.color_pair(2) | curses.A_DIM
        )
        try:
            stdscr.addstr(row, x, text, attr)
        except curses.error:
            pass
        x += len(text)
    return x
