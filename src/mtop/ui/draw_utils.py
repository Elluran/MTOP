"""Small drawing helpers shared by the curses screens."""

import curses

from mtop.ui.constants import PAIR_HEADER, POLL_TIMEOUT_MS


def safe_addstr(win, y, x, text, attr=0):
    """``win.addstr`` that never raises.

    Clips the text to the window's last column and swallows the
    ``curses.error`` raised when writing off-screen — the cases every screen
    previously guarded by hand.

    Text that reaches the last column goes through ``insstr``, which does not
    advance the cursor and so does not fail on the bottom-right cell (``insch``
    is not an option: it cannot carry non-latin-1 characters such as ``─``).
    """
    try:
        _, width = win.getmaxyx()
        clipped = text[: max(0, width - x)]
        if not clipped:
            return
        if x + len(clipped) >= width:
            win.insstr(y, x, clipped, attr)
        else:
            win.addstr(y, x, clipped, attr)
    except curses.error:
        pass


def draw_screen_header(stdscr, text):
    """Draw the shared two-row screen header (title + rule) every view uses."""
    height, width = stdscr.getmaxyx()
    safe_addstr(
        stdscr, 0, 0, text[:width],
        curses.color_pair(PAIR_HEADER) | curses.A_BOLD
    )
    if height > 1:
        safe_addstr(
            stdscr, 1, 0, "─" * width,
            curses.color_pair(PAIR_HEADER)
        )


def restore_poll_mode(stdscr):
    """Return ``stdscr`` to the main loop's poll mode after a modal closes."""
    stdscr.nodelay(False)
    stdscr.timeout(POLL_TIMEOUT_MS)
