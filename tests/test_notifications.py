import unittest
from unittest import mock

from helpers import make_mock_win, make_stdscr

import mtop.ui.notifications as notifications
from mtop.ui.notifications import show_notification


@mock.patch("curses.color_pair", return_value=0)
class ShowNotificationTest(unittest.TestCase):
    def test_box_notification(self, _):
        stdscr = make_stdscr()
        win = make_mock_win(5, 30, 9, 25)
        with mock.patch.object(
            notifications.curses, "newwin", return_value=win
        ) as newwin:
            show_notification(stdscr, "hello")
        newwin.assert_called_once()
        win.box.assert_called_once()
        win.getch.assert_called_once()
        texts = [call.args[2] for call in win.addstr.call_args_list]
        self.assertIn("hello", texts)

    def test_tiny_terminal_inline_fallback(self, _):
        stdscr = make_stdscr(height=4, width=20)
        show_notification(stdscr, "hello")
        stdscr.erase.assert_called_once()
        stdscr.getch.assert_called_once()
        # Waits for a keypress, then restores poll mode.
        stdscr.timeout.assert_any_call(-1)
        stdscr.timeout.assert_any_call(200)


if __name__ == "__main__":
    unittest.main()
