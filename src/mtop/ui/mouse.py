"""Shared mouse-wheel helpers for the curses UI.

Enabling wheel events and decoding their direction is fiddly across ncurses
builds (``BUTTON5_PRESSED`` and the wheel bits are not always defined), so the
logic lives here and is reused by every scrollable screen.
"""

import curses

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


def wheel_direction():
    """Return -1 for a wheel-up event, +1 for wheel-down, else 0.

    Call right after ``getch()`` returns ``curses.KEY_MOUSE``. Consumes the
    queued mouse event via ``getmouse``.
    """
    try:
        _, _, _, _, bstate = curses.getmouse()
    except curses.error:
        return 0
    if bstate & curses.BUTTON4_PRESSED:
        return -1
    if bstate & _BUTTON5_PRESSED:
        return 1
    return 0
