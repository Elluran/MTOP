"""Shared tab panel drawn at the bottom of every view.

The tab order and labels live here so every screen (jobs, queue, jupyter,
nodes, settings) renders the same panel. A view highlights its own key and
returns one of these keys (or ``"quit"``) to ask the caller to switch tabs.
"""
import curses

# (key, label) in display order; keys double as the destination strings
# returned by the tab views.
TABS = [
    ("jobs", "1 Jobs"),
    ("queue", "2 Queue"),
    ("jupyter", "3 Jupyter"),
    ("nodes", "4 Nodes"),
    ("settings", "5 Settings"),
]


def draw_tabs(stdscr, row, active="jobs"):
    """Draw the tab panel at ``row`` starting from the left edge.

    Only the currently active tab is colored; the others are dimmed.
    Returns the x position just after the last drawn tab.
    """
    _, width = stdscr.getmaxyx()
    x = 1
    for key, label in TABS:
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
