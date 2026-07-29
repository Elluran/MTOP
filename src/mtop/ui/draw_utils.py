"""Small drawing helpers shared by the curses screens."""

import curses

from mtop.ui.constants import POLL_TIMEOUT_MS


def safe_addstr(win, y, x, text, attr=0):
    """``win.addstr`` that never raises.

    Clips the text to the window's last writable column and swallows the
    ``curses.error`` raised when writing off-screen or to the bottom-right
    cell — the two cases every screen previously guarded by hand.
    """
    try:
        _, width = win.getmaxyx()
        win.addstr(y, x, text[: max(0, width - 1 - x)], attr)
    except curses.error:
        pass


def restore_poll_mode(stdscr):
    """Return ``stdscr`` to the main loop's poll mode after a modal closes."""
    stdscr.nodelay(False)
    stdscr.timeout(POLL_TIMEOUT_MS)
