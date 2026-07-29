import curses
import unittest
from unittest import mock

from mtop.ui.mouse import _BUTTON5_PRESSED, wheel_direction


class WheelDirectionTest(unittest.TestCase):
    def test_wheel_up(self):
        self.assertEqual(wheel_direction((5, 5, curses.BUTTON4_PRESSED)), -1)

    def test_wheel_down(self):
        self.assertEqual(wheel_direction((5, 5, _BUTTON5_PRESSED)), 1)

    def test_click_is_not_a_wheel_event(self):
        self.assertEqual(wheel_direction((5, 5, curses.BUTTON1_CLICKED)), 0)

    def test_consumes_queued_event_when_omitted(self):
        with mock.patch(
            "mtop.ui.mouse.mouse_event",
            return_value=(1, 2, curses.BUTTON4_PRESSED),
        ):
            self.assertEqual(wheel_direction(), -1)

    def test_no_queued_event_returns_zero(self):
        with mock.patch("mtop.ui.mouse.mouse_event", return_value=None):
            self.assertEqual(wheel_direction(), 0)


if __name__ == "__main__":
    unittest.main()
