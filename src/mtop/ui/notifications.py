import curses
from mtop.text_utils import wrap_text

def show_notification(stdscr, message: str):
    """Show a notification message."""
    height, width = stdscr.getmaxyx()
    if height < 5 or width < 22:
        stdscr.erase()
        try:
            stdscr.addstr(0, 0, message[: max(0, width - 1)], curses.color_pair(5))
        except curses.error:
            pass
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

    msg_win.addstr(1, 2, "Notification", curses.color_pair(4) | curses.A_BOLD)
    wrapped_msg = wrap_text(message, max(1, msg_width - 4))
    for i, line in enumerate(wrapped_msg[:2]):
        msg_win.addstr(2 + i, 2, line, curses.color_pair(2))

    msg_win.addstr(msg_height - 2, 2, "Press any key...", curses.color_pair(6))
    msg_win.refresh()

    msg_win.getch()
    msg_win.clear()
    del msg_win