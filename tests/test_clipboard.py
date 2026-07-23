import base64
import curses
import unittest
from unittest import mock

from mtop.clipboard import copy_to_clipboard
from mtop.ui.mouse import is_left_click


class ClipboardTest(unittest.TestCase):
    def test_osc52_payload_written_to_tty(self):
        mocked_open = mock.mock_open()
        with mock.patch("builtins.open", mocked_open):
            self.assertTrue(copy_to_clipboard("job-42"))
        mocked_open.assert_called_once_with("/dev/tty", "w")
        handle = mocked_open()
        written = "".join(
            call.args[0] for call in handle.write.call_args_list
        )
        expected = base64.b64encode(b"job-42").decode("ascii")
        self.assertEqual(written, f"\x1b]52;c;{expected}\x07")

    def test_empty_text_copies_nothing(self):
        with mock.patch("builtins.open") as mocked_open:
            self.assertFalse(copy_to_clipboard(""))
        mocked_open.assert_not_called()

    def test_falls_back_to_stdout_without_tty(self):
        with mock.patch("builtins.open", side_effect=OSError):
            with mock.patch("sys.stdout") as stdout:
                self.assertTrue(copy_to_clipboard("job-42"))
                self.assertTrue(stdout.write.called)

    def test_false_when_nothing_writable(self):
        with mock.patch("builtins.open", side_effect=OSError):
            with mock.patch("sys.stdout") as stdout:
                stdout.write.side_effect = OSError
                self.assertFalse(copy_to_clipboard("job-42"))


class IsLeftClickTest(unittest.TestCase):
    def test_click_and_press(self):
        self.assertTrue(is_left_click(curses.BUTTON1_CLICKED))
        self.assertTrue(is_left_click(curses.BUTTON1_PRESSED))

    def test_other_buttons_are_not_clicks(self):
        self.assertFalse(is_left_click(curses.BUTTON1_RELEASED))
        self.assertFalse(is_left_click(curses.BUTTON3_CLICKED))
        self.assertFalse(is_left_click(curses.BUTTON4_PRESSED))
        self.assertFalse(is_left_click(0))


if __name__ == "__main__":
    unittest.main()
