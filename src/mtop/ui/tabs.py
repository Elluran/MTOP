"""Shared tab panel drawn at the bottom of every view.

The tab order and labels live here so every screen (jobs, queue, jupyter,
nodes, tags, settings) renders the same panel. A view highlights its own key
and returns one of these keys (or ``"quit"``) to ask the caller to switch
tabs.

Tabs can be disabled in the Settings tab (persisted as ``tabs`` in
config.toml). Only enabled tabs are drawn, and their number shortcuts adapt
to the enabled set (1..N in display order). Settings always stays enabled
(it is the only way back to the tab configuration); Jobs can be disabled,
which only hides its tab — the main view still shows jobs.

The panel is clickable: ``tab_at`` maps a mouse click on the footer row to
a tab key, and ``draw_hints``/``hint_at`` do the same for actionable footer
hints (e.g. "Tab filters", "/ search") drawn next to the tabs.
"""
import curses

from mtop.config import config as cfg
from mtop.ui.constants import PAIR_INFO, PAIR_NORMAL, PAIR_SELECTED
from mtop.ui.draw_utils import safe_addstr

# (key, label) in display order; keys double as the destination strings
# returned by the tab views. Numbers are assigned dynamically (see
# enabled_tabs), so labels here carry no digit.
TAB_DEFS = [
    ("jobs", "Jobs"),
    ("queue", "Queue"),
    ("jupyter", "Jupyter"),
    ("nodes", "Nodes"),
    ("tags", "Tags"),
    ("settings", "Settings"),
]

# Settings is the only way back to the tab configuration, so it is not
# selectable in the Tabs modal and always stays enabled. Jobs (the main
# screen) can be disabled: its tab and number shortcut disappear, but the
# main view itself still shows jobs.
ALWAYS_ENABLED = ("settings",)

# Tabs whose data (allocations, queues, pods, GPU metrics) exists only on the
# public API, so they are hidden in gateway mode.
PUBLIC_API_ONLY = ("queue", "jupyter", "nodes", "tags")


def available_tab_defs():
    if getattr(cfg, "use_gateway", False):
        return [td for td in TAB_DEFS if td[0] not in PUBLIC_API_ONLY]
    return list(TAB_DEFS)


def enabled_tab_keys():
    """Keys of the enabled tabs in display order (settings always on)."""
    available = available_tab_defs()
    saved = getattr(cfg, "tabs", None)
    if saved is None:
        return [key for key, _ in available]
    saved = set(saved)
    return [
        key
        for key, _ in available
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


def tab_spans(width):
    """``(key, text, start_x, end_x)`` for each tab drawn at ``width``.

    This is the single source of the panel layout: ``draw_tabs`` renders it
    and ``tab_at`` hit-tests mouse clicks against it, so the two can never
    drift apart.
    """
    x = 1
    spans = []
    for key, label in enabled_tabs():
        if x >= width - 1:
            break
        text = f" {label} "[: max(0, width - 1 - x)]
        if not text:
            break
        spans.append((key, text, x, x + len(text)))
        x += len(text)
    return spans


def tab_at(x, width):
    """Tab key under footer column ``x`` (at screen ``width``), or None."""
    for key, _, start, end in tab_spans(width):
        if start <= x < end:
            return key
    return None


def draw_tabs(stdscr, row, active="jobs"):
    """Draw the tab panel at ``row`` starting from the left edge.

    Only the currently active tab is colored; the others are dimmed.
    Returns the x position just after the last drawn tab.
    """
    _, width = stdscr.getmaxyx()
    x = 1
    for key, text, start, end in tab_spans(width):
        attr = (
            curses.color_pair(PAIR_SELECTED) | curses.A_BOLD
            if key == active
            else curses.color_pair(PAIR_NORMAL) | curses.A_DIM
        )
        safe_addstr(stdscr, row, start, text, attr)
        x = end
    return x


# Separator between footer hint segments; matches the historical look of
# the footers ("Tab filters · / search · ...").
HINT_SEP = " · "


def draw_hints(stdscr, row, x, segments, max_width, attr=None):
    """Draw footer hint segments, returning click spans for the active ones.

    ``segments`` is a list of ``(text, action)`` pairs, joined with
    ``HINT_SEP``; ``action`` may be None for purely informational hints.
    Returns a ``(action, start_x, end_x)`` entry per segment that carried an
    action, for later hit-testing with ``hint_at``. Drawing stops when
    ``max_width`` is exhausted.
    """
    if attr is None:
        attr = curses.color_pair(PAIR_INFO)
    spans = []
    remaining = max(0, max_width)
    for index, (text, action) in enumerate(segments):
        if index:
            if remaining < len(HINT_SEP):
                break
            safe_addstr(stdscr, row, x, HINT_SEP, attr)
            x += len(HINT_SEP)
            remaining -= len(HINT_SEP)
        text = text[:remaining]
        if not text:
            break
        safe_addstr(stdscr, row, x, text, attr)
        if action is not None:
            spans.append((action, x, x + len(text)))
        x += len(text)
        remaining -= len(text)
    return spans


def hint_at(spans, x):
    """Action of the hint segment under footer column ``x``, or None."""
    for action, start, end in spans:
        if start <= x < end:
            return action
    return None
