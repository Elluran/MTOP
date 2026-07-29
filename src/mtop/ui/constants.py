"""Shared UI constants: named color pairs, key codes, and timing.

Color pair numbers are allocated in one place so screens can't drift apart:
pairs 1-7 are the shared palette initialized by ``setup_colors``; the tags
screen's share-bar segments start at ``SEGMENT_PAIR_BASE``.
"""

# Shared color pairs (initialized by curses_app.setup_colors).
PAIR_SELECTED = 1
PAIR_NORMAL = 2
PAIR_HEADER = 3
PAIR_SUCCESS = 4
PAIR_ERROR = 5
PAIR_INFO = 6
PAIR_RUNNING = 7

# First color pair reserved for the tags screen's share-bar segments.
SEGMENT_PAIR_BASE = 16

# Key codes not exposed as named curses constants.
KEY_ESC = 27
KEY_CTRL_C = 3
# Enter arrives as \n or \r depending on the terminal; curses.KEY_ENTER
# covers the numpad key.
KEY_ENTER_CHARS = (10, 13)

# Main-loop getch poll timeout (ms); modals switch to -1 (blocking).
POLL_TIMEOUT_MS = 200
