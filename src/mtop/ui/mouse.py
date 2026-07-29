"""Shared mouse helpers for the curses UI.

Enabling wheel events and decoding their direction is fiddly across ncurses
builds (``BUTTON5_PRESSED`` and the wheel bits are not always defined), so the
logic lives here and is reused by every scrollable screen. The click helpers
support click-to-copy in the job table.
"""

import curses
from contextlib import suppress

# Wheel-down is not exposed as a named constant on some ncurses builds; fall
# back to its well-known bitmask (1 << 21).
_BUTTON5_PRESSED = getattr(curses, "BUTTON5_PRESSED", 0x200000)


def enable_mouse():
    """Turn on reporting of mouse-wheel (and button) events.

    Safe to call more than once. Does nothing if the terminal/curses build
    has no mouse support.
    """
    try:
        # Only wheel/button presses; position reports would flood ``getch``
        # in loops that don't consume the mouse event.
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        # No click-vs-drag resolution delay: makes the wheel feel responsive.
        curses.mouseinterval(0)
    except curses.error:
        pass


def disable_mouse():
    """Turn off mouse reporting so the terminal handles the mouse natively.

    While curses captures the mouse, terminals can't select/copy text, so
    screens where selection matters (logs) should release it with this and
    re-enable it via ``enable_mouse`` when done.
    """
    with suppress(curses.error):
        curses.mousemask(0)


def mouse_event():
    """Return ``(x, y, bstate)`` for the queued mouse event, or ``None``.

    Call right after ``getch()`` returns ``curses.KEY_MOUSE``. Consumes the
    queued mouse event via ``getmouse`` — call exactly one of this or
    ``wheel_direction`` (without arguments) per ``KEY_MOUSE``.
    """
    try:
        _, x, y, _, bstate = curses.getmouse()
    except curses.error:
        return None
    return x, y, bstate


def wheel_direction(event=None):
    """Return -1 for a wheel-up event, +1 for wheel-down, else 0.

    ``event`` may be an ``(x, y, bstate)`` tuple already obtained from
    ``mouse_event``; when omitted, the queued mouse event is consumed via
    ``mouse_event`` (call right after ``getch()`` returns
    ``curses.KEY_MOUSE``).
    """
    if event is None:
        event = mouse_event()
    if event is None:
        return 0
    _, _, bstate = event
    if bstate & curses.BUTTON4_PRESSED:
        return -1
    if bstate & _BUTTON5_PRESSED:
        return 1
    return 0


def is_left_click(bstate):
    """True when ``bstate`` reports a left-button press or click."""
    return bool(bstate & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED))


def window_coords(win, x, y):
    """Translate screen coords (from ``mouse_event``) to window-local ones.

    Returns ``(wy, wx)`` when the point lies inside ``win``, else ``None``.
    Useful for click hit-testing in modal windows, since ``getmouse``
    reports absolute screen coordinates regardless of the input window.
    """
    beg_y, beg_x = win.getbegyx()
    wy, wx = y - beg_y, x - beg_x
    max_y, max_x = win.getmaxyx()
    if 0 <= wy < max_y and 0 <= wx < max_x:
        return wy, wx
    return None
