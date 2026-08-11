"""Tests for MainScreen: layout geometry, click hit-testing, footer content.

Curses is a MagicMock throughout, so these pin the arithmetic and the recorded
click spans rather than the actual painting.
"""

import unittest
from unittest import mock

from helpers import all_tabs, make_mock_win, make_stdscr

from mtop.ui import main_screen
from mtop.ui.constants import PAIR_WARNING
from mtop.ui.main_screen import MainFrame, MainScreen


def _frame(**overrides):
    values = {
        "jobs": [],
        "selected_job": 0,
        "expanded_job_names": set(),
        "node_states": {},
        "columns": ["Job Name", "Status"],
        "filter_label": "ALL",
        "search_query": "",
    }
    values.update(overrides)
    return MainFrame(**values)


def _make_screen(height=24, width=80, win_y=7, win_x=0):
    stdscr = make_stdscr(height=height, width=width)
    window = make_mock_win(max(1, height - 8), width, win_y, win_x)
    with mock.patch.object(main_screen.curses, "newwin", return_value=window):
        return MainScreen(stdscr)


class GeometryTest(unittest.TestCase):
    def test_jobs_window_fills_the_space_between_bars_and_footer(self):
        stdscr = make_stdscr(height=24, width=80)
        with mock.patch.object(main_screen.curses, "newwin") as newwin:
            MainScreen(stdscr)
        newwin.assert_called_once_with(16, 80, 7, 0)

    def test_tiny_terminal_gets_a_one_row_window_at_the_top(self):
        stdscr = make_stdscr(height=5, width=10)
        with mock.patch.object(main_screen.curses, "newwin") as newwin:
            MainScreen(stdscr)
        newwin.assert_called_once_with(1, 10, 0, 0)

    def test_resize_refits_the_window_to_the_new_size(self):
        screen = _make_screen()
        screen.stdscr.getmaxyx.return_value = (40, 120)
        screen.resize()
        screen.jobs_window.resize.assert_called_once_with(32, 120)
        screen.jobs_window.mvwin.assert_called_once_with(7, 0)
        self.assertEqual((screen.height, screen.width), (40, 120))


class JobNameHitTestTest(unittest.TestCase):
    def setUp(self):
        self.screen = _make_screen()
        self.screen.job_name_col_width = 20
        # Rows are in jobs_window coordinates; the window starts at y=7.
        self.screen.job_row_spans = [(0, "job-a", 1, 1), (1, "job-b", 2, 4)]

    def test_click_inside_the_name_column_finds_the_row(self):
        self.assertEqual(self.screen.job_name_at(0, 8), "job-a")
        self.assertEqual(self.screen.job_name_at(19, 9), "job-b")

    def test_click_on_a_continuation_row_of_a_wrapped_job(self):
        self.assertEqual(self.screen.job_name_at(5, 11), "job-b")

    def test_click_right_of_the_name_column_is_ignored(self):
        self.assertIsNone(self.screen.job_name_at(20, 8))

    def test_click_outside_any_drawn_row_is_ignored(self):
        self.assertIsNone(self.screen.job_name_at(0, 7))
        self.assertIsNone(self.screen.job_name_at(0, 99))

    def test_window_offset_is_subtracted(self):
        screen = _make_screen(win_y=3, win_x=10)
        screen.job_name_col_width = 5
        screen.job_row_spans = [(0, "job-a", 0, 0)]
        self.assertEqual(screen.job_name_at(12, 3), "job-a")
        self.assertIsNone(screen.job_name_at(2, 3))


class JobRowHitTestTest(unittest.TestCase):
    def setUp(self):
        self.screen = _make_screen()
        self.screen.job_name_col_width = 20
        # Rows are in jobs_window coordinates; the window starts at y=7.
        self.screen.job_row_spans = [(3, "job-a", 1, 1), (4, "job-b", 2, 4)]

    def test_any_column_of_a_row_selects_it(self):
        self.assertEqual(self.screen.job_row_at(0, 8), 3)
        self.assertEqual(self.screen.job_row_at(99, 9), 4)

    def test_continuation_rows_belong_to_their_job(self):
        self.assertEqual(self.screen.job_row_at(5, 11), 4)

    def test_click_outside_any_drawn_row_is_ignored(self):
        self.assertIsNone(self.screen.job_row_at(0, 7))
        self.assertIsNone(self.screen.job_row_at(0, 99))


class ColumnHeaderHitTestTest(unittest.TestCase):
    def setUp(self):
        self.screen = _make_screen()
        # Header row 1 in jobs_window coordinates; the window starts at y=7.
        self.screen.header_col_spans = [
            ("Job Name", 1, 0, 20), ("Status", 1, 21, 30)
        ]

    def test_click_on_a_header_returns_its_column(self):
        self.assertEqual(self.screen.column_header_at(0, 8), "Job Name")
        self.assertEqual(self.screen.column_header_at(19, 8), "Job Name")
        self.assertEqual(self.screen.column_header_at(21, 8), "Status")

    def test_click_off_the_header_row_or_between_columns_is_ignored(self):
        self.assertIsNone(self.screen.column_header_at(0, 9))
        self.assertIsNone(self.screen.column_header_at(20, 8))
        self.assertIsNone(self.screen.column_header_at(30, 8))


@mock.patch("curses.color_pair", return_value=0)
class FooterTest(unittest.TestCase):
    def _screen(self):
        # Wide terminal: on a narrow one the tabs and the status text leave no
        # room for hints at all, and none are drawn.
        return _make_screen(width=200)

    def _hints(self, screen, frame):
        """Draw and return the (text, action) segments handed to draw_hints."""
        with all_tabs(), mock.patch.object(
            main_screen, "draw_hints", return_value=[]
        ) as draw_hints, mock.patch.object(
            main_screen, "draw_job_list", return_value=(0, [], [])
        ), mock.patch.object(main_screen.curses, "doupdate"):
            screen.draw(frame)
        return draw_hints.call_args[0][3]

    def test_default_hints_expose_the_clickable_actions(self, _pair):
        screen = self._screen()
        actions = [action for _, action in self._hints(screen, _frame())]
        self.assertEqual(
            [a for a in actions if a], ["filter", "search", "sort", "columns"]
        )

    def test_notice_replaces_the_hints_until_it_expires(self, _pair):
        screen = self._screen()
        screen.set_notice("Copied: job-a", seconds=60)
        self.assertEqual(self._hints(screen, _frame()), [("Copied: job-a", None)])

        screen.set_notice("Copied: job-a", seconds=0)
        self.assertGreater(len(self._hints(screen, _frame())), 1)

    def test_notice_is_drawn_in_its_own_color(self, pair):
        pair.side_effect = lambda number: number
        screen = self._screen()
        with all_tabs(), mock.patch.object(
            main_screen, "draw_hints", return_value=[]
        ) as draw_hints, mock.patch.object(
            main_screen, "draw_job_list", return_value=(0, [], [])
        ), mock.patch.object(main_screen.curses, "doupdate"):
            screen.draw(_frame())
            self.assertIsNone(draw_hints.call_args[0][5])

            screen.set_notice("Update available", seconds=60, pair=PAIR_WARNING)
            screen.draw(_frame())
            self.assertEqual(draw_hints.call_args[0][5], PAIR_WARNING)

    def test_esc_hint_follows_the_search_state(self, _pair):
        screen = self._screen()
        texts = [text for text, _ in self._hints(screen, _frame())]
        self.assertIn("Ctrl+C: quit", texts)
        texts = [
            text for text, _ in self._hints(screen, _frame(search_query="abc"))
        ]
        self.assertIn("Esc: clear search", texts)

    def test_hint_action_at_uses_the_recorded_spans(self, _pair):
        screen = _make_screen()
        screen.footer_hint_spans = [("filter", 5, 10)]
        self.assertEqual(screen.hint_action_at(5), "filter")
        self.assertIsNone(screen.hint_action_at(11))


@mock.patch("curses.color_pair", return_value=0)
class DrawTest(unittest.TestCase):
    def test_draw_records_the_job_list_layout(self, _pair):
        screen = _make_screen()
        spans = [("job-a", 1, 2)]
        header_spans = [("Job Name", 1, 0, 18)]
        with all_tabs(), mock.patch.object(
            main_screen, "draw_job_list", return_value=(18, spans, header_spans)
        ) as draw_job_list, mock.patch.object(main_screen.curses, "doupdate"):
            screen.draw(_frame(jobs=[{"job_name": "job-a"}], selected_job=0))
        self.assertEqual(screen.job_name_col_width, 18)
        self.assertEqual(screen.job_row_spans, spans)
        self.assertEqual(screen.header_col_spans, header_spans)
        window, jobs, selected, expanded, node_states = draw_job_list.call_args[0]
        self.assertIs(window, screen.jobs_window)
        self.assertEqual(jobs, [{"job_name": "job-a"}])
        self.assertEqual(selected, 0)

    def test_flush_false_skips_the_screen_update(self, _pair):
        screen = _make_screen()
        with all_tabs(), mock.patch.object(
            main_screen, "draw_job_list", return_value=(0, [], [])
        ), mock.patch.object(main_screen.curses, "doupdate") as doupdate:
            screen.draw(_frame(), flush=False)
            doupdate.assert_not_called()
            screen.draw(_frame())
            doupdate.assert_called_once()


class HeaderTest(unittest.TestCase):
    def test_header_is_typed_out_one_symbol_at_a_time(self):
        screen = _make_screen()
        screen.header_suffix = " - hi"
        painted = []
        with mock.patch.object(main_screen.time, "sleep"), mock.patch.object(
            MainScreen, "_paint_header_line",
            lambda self: painted.append(self._revealed_header())
        ):
            screen.animate_header()
        self.assertEqual(
            painted, ["MTOP ", "MTOP -", "MTOP - ", "MTOP - h", "MTOP - hi"]
        )

    def test_animation_stops_on_request(self):
        screen = _make_screen()
        screen.header_suffix = " - hi"
        screen.header_animation_stop = True
        with mock.patch.object(main_screen.time, "sleep"), mock.patch.object(
            MainScreen, "_paint_header_line"
        ) as paint:
            screen.animate_header()
        paint.assert_not_called()

    def test_header_property_is_the_full_text(self):
        screen = _make_screen()
        self.assertEqual(screen.header, screen.header_prefix + screen.header_suffix)


if __name__ == "__main__":
    unittest.main()
