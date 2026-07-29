import curses

from mtop.text_utils import wrap_text
from mtop.ui.constants import PAIR_ERROR, PAIR_INFO, PAIR_NORMAL, PAIR_SUCCESS
from mtop.ui.draw_utils import safe_addstr


def show_notification(stdscr, message: str):
    """Show a notification message."""
    height, width = stdscr.getmaxyx()
    if height < 5 or width < 22:
        stdscr.erase()
        safe_addstr(stdscr, 0, 0, message[: max(0, width - 1)], curses.color_pair(PAIR_ERROR))
        stdscr.nodelay(False)
        stdscr.timeout(-1)
        stdscr.getch()
        stdscr.timeout(200)
        return

    msg_width = max(20, min(len(message) + 4, width - 2))
    msg_height = 5
    msg_y = (height - msg_height) // 2
    msg_x = (width - msg_width) // 2

    # Create notification window
    msg_win = curses.newwin(msg_height, msg_width, msg_y, msg_x)
    msg_win.box()

    msg_win.addstr(1, 2, "Notification", curses.color_pair(PAIR_SUCCESS) | curses.A_BOLD)
    wrapped_msg = wrap_text(message, max(1, msg_width - 4))
    for i, line in enumerate(wrapped_msg[:2]):
        msg_win.addstr(2 + i, 2, line, curses.color_pair(PAIR_NORMAL))

    msg_win.addstr(msg_height - 2, 2, "Press any key...", curses.color_pair(PAIR_INFO))
    msg_win.refresh()

    msg_win.getch()
    msg_win.clear()
    del msg_win
