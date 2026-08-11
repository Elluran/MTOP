import curses
import unittest
from unittest import mock
from unittest.mock import MagicMock

from helpers import all_tabs, make_mock_win, make_stdscr

from mtop.ui.mouse import window_coords
from mtop.ui.tabs import draw_hints, draw_tabs, hint_at, tab_at, tab_spans


class TabSpansTest(unittest.TestCase):
    def test_spans_cover_all_tabs_left_to_right(self):
        with all_tabs():
            spans = tab_spans(80)
        keys = [key for key, _, _, _ in spans]
        self.assertEqual(
            keys, ["jobs", "queue", "jupyter", "nodes", "tags", "settings"]
        )
        # Spans are contiguous and start at column 1.
        self.assertEqual(spans[0][2], 1)
        for (_, _, _, end), (_, _, next_start, _) in zip(spans, spans[1:]):
            self.assertEqual(end, next_start)

    def test_tab_at_hits_each_tab(self):
        with all_tabs():
            for key, _, start, end in tab_spans(80):
                self.assertEqual(tab_at(start, 80), key)
                self.assertEqual(tab_at(end - 1, 80), key)
                self.assertIsNone(tab_at(end, 80) if key == "settings" else None)

    def test_tab_at_returns_none_outside_tabs(self):
        with all_tabs():
            self.assertIsNone(tab_at(0, 80))
            self.assertIsNone(tab_at(79, 80))

    def test_tab_at_respects_enabled_tabs(self):
        with mock.patch("mtop.ui.tabs.cfg.tabs", ["jobs", "settings"], create=True):
            spans = tab_spans(80)
            keys = [key for key, _, _, _ in spans]
            self.assertEqual(keys, ["jobs", "settings"])
            # Settings is numbered 2 now, and queue is gone.
            self.assertEqual(tab_at(spans[1][2], 80), "settings")

    def test_narrow_screen_truncates(self):
        with all_tabs():
            spans = tab_spans(10)
            self.assertTrue(all(end <= 10 for _, _, _, end in spans))

    def test_draw_tabs_matches_spans(self):
        stdscr = MagicMock()
        stdscr.getmaxyx.return_value = (24, 80)
        with all_tabs():
            spans = tab_spans(80)
            with mock.patch("curses.color_pair", return_value=0):
                end_x = draw_tabs(stdscr, 23, active="jobs")
        self.assertEqual(end_x, spans[-1][3])
        drawn = {
            (call.args[0], call.args[1], call.args[2])
            for call in stdscr.addstr.call_args_list
        }
        for _, text, start, _ in spans:
            self.assertIn((23, start, text), drawn)


class DrawHintsTest(unittest.TestCase):
    def _draw(self, segments, max_width=78):
        stdscr = make_stdscr()
        spans = draw_hints(stdscr, 23, 5, segments, max_width, attr=0)
        return stdscr, spans

    def test_segments_joined_with_separator(self):
        stdscr, _ = self._draw([("aa", None), ("bb", None)])
        texts = [call.args[2] for call in stdscr.addstr.call_args_list]
        self.assertEqual("".join(texts), "aa · bb")

    def test_spans_only_for_actionable_segments(self):
        _, spans = self._draw([("aa", "A"), ("bb", None), ("cccc", "C")])
        # "aa" at 5..7, " · " at 7..10, "bb" at 10..12, " · ", "cccc" at 15..19.
        self.assertEqual(spans, [("A", 5, 7), ("C", 15, 19)])

    def test_hint_at(self):
        spans = [("A", 5, 7), ("C", 13, 17)]
        self.assertEqual(hint_at(spans, 5), "A")
        self.assertEqual(hint_at(spans, 6), "A")
        self.assertIsNone(hint_at(spans, 7))
        self.assertIsNone(hint_at(spans, 10))
        self.assertEqual(hint_at(spans, 16), "C")
        self.assertIsNone(hint_at(spans, 17))

    def test_truncation_drops_tail_segments(self):
        stdscr, spans = self._draw(
            [("aa", "A"), ("bb", "B"), ("cc", "C")], max_width=8
        )
        texts = [call.args[2] for call in stdscr.addstr.call_args_list]
        self.assertEqual("".join(texts), "aa · bb")
        self.assertEqual(spans, [("A", 5, 7), ("B", 10, 12)])

    def test_zero_width_draws_nothing(self):
        stdscr, spans = self._draw([("aa", "A")], max_width=0)
        stdscr.addstr.assert_not_called()
        self.assertEqual(spans, [])


class WindowCoordsTest(unittest.TestCase):
    def test_inside(self):
        win = MagicMock()
        win.getbegyx.return_value = (5, 10)
        win.getmaxyx.return_value = (20, 40)
        self.assertEqual(window_coords(win, 12, 7), (2, 2))
        self.assertEqual(window_coords(win, 10, 5), (0, 0))
        self.assertEqual(window_coords(win, 49, 24), (19, 39))

    def test_outside(self):
        win = MagicMock()
        win.getbegyx.return_value = (5, 10)
        win.getmaxyx.return_value = (20, 40)
        self.assertIsNone(window_coords(win, 9, 5))
        self.assertIsNone(window_coords(win, 10, 4))
        self.assertIsNone(window_coords(win, 50, 5))
        self.assertIsNone(window_coords(win, 10, 25))


@mock.patch("curses.color_pair", return_value=0)
class FilterMenuClickTest(unittest.TestCase):
    def _menu_geometry(self, rows_count):
        menu_height = rows_count + 5
        menu_width = 37  # from the 33-char hint + padding
        return menu_height, menu_width, (24 - menu_height) // 2, (80 - menu_width) // 2

    def test_click_toggles_item(self, _):
        from mtop.ui import status_filter_menu as sfm

        # rows: header + 2 items -> items at local rows 5 and 6 (rows_top=4).
        menu_h, menu_w, menu_y, menu_x = self._menu_geometry(3)
        win = make_mock_win(menu_h, menu_w, menu_y, menu_x, [curses.KEY_MOUSE, 27])
        # Click "Failed" (local row 6, col 2).
        click = (menu_x + 2, menu_y + 6, curses.BUTTON1_CLICKED)
        with (
            mock.patch.object(sfm.curses, "newwin", return_value=win),
            mock.patch.object(sfm, "mouse_event", return_value=click),
        ):
            result = sfm.show_filter_menu(
                make_stdscr(),
                [("Statuses", ["Running", "Failed"])],
                {(0, "Running")},
            )
        self.assertEqual(result, {(0, "Running"), (0, "Failed")})

    def test_click_header_does_nothing(self, _):
        from mtop.ui import status_filter_menu as sfm

        menu_h, menu_w, menu_y, menu_x = self._menu_geometry(3)
        win = make_mock_win(menu_h, menu_w, menu_y, menu_x, [curses.KEY_MOUSE, 27])
        # Click the header row (local row 4, i.e. rows_top).
        click = (menu_x + 2, menu_y + 4, curses.BUTTON1_CLICKED)
        with (
            mock.patch.object(sfm.curses, "newwin", return_value=win),
            mock.patch.object(sfm, "mouse_event", return_value=click),
        ):
            result = sfm.show_filter_menu(
                make_stdscr(),
                [("Statuses", ["Running", "Failed"])],
                {(0, "Running")},
            )
        self.assertEqual(result, {(0, "Running")})

    def test_click_outside_ignored(self, _):
        from mtop.ui import status_filter_menu as sfm

        menu_h, menu_w, menu_y, menu_x = self._menu_geometry(3)
        win = make_mock_win(menu_h, menu_w, menu_y, menu_x, [curses.KEY_MOUSE, 27])
        click = (1, 1, curses.BUTTON1_CLICKED)  # far outside the window
        with (
            mock.patch.object(sfm.curses, "newwin", return_value=win),
            mock.patch.object(sfm, "mouse_event", return_value=click),
        ):
            result = sfm.show_filter_menu(
                make_stdscr(),
                [("Statuses", ["Running", "Failed"])],
                {(0, "Running")},
            )
        self.assertEqual(result, {(0, "Running")})

    def test_click_radio_item(self, _):
        from mtop.ui import status_filter_menu as sfm

        menu_h, menu_w, menu_y, menu_x = self._menu_geometry(3)
        win = make_mock_win(menu_h, menu_w, menu_y, menu_x, [curses.KEY_MOUSE, 27])
        click = (menu_x + 2, menu_y + 6, curses.BUTTON1_CLICKED)
        with (
            mock.patch.object(sfm.curses, "newwin", return_value=win),
            mock.patch.object(sfm, "mouse_event", return_value=click),
        ):
            result = sfm.show_filter_menu(
                make_stdscr(),
                [("Sort by", ["Created", "GPUs"])],
                {(0, "Created")},
                radio_sections={0},
            )
        self.assertEqual(result, {(0, "GPUs")})


@mock.patch("curses.curs_set")
@mock.patch("curses.color_pair", return_value=0)
class WorkspaceMenuClickTest(unittest.TestCase):
    def test_click_selects_item(self, *mocks):
        from mtop.ui import workspace_menu as wsm

        menu_height = 3 + 6
        menu_width = 35
        menu_y, menu_x = (24 - menu_height) // 2, (80 - menu_width) // 2
        win = make_mock_win(
            menu_height, menu_width, menu_y, menu_x, [curses.KEY_MOUSE]
        )
        # Click the second item (local row rows_top + 1 = 5).
        click = (menu_x + 2, menu_y + 5, curses.BUTTON1_CLICKED)
        with (
            mock.patch.object(wsm.curses, "newwin", return_value=win),
            mock.patch.object(wsm, "mouse_event", return_value=click),
        ):
            result = wsm.show_workspace_menu(make_stdscr(), ["A", "B", "C"])
        self.assertEqual(result, "B")

    def test_esc_still_aborts(self, *mocks):
        from mtop.ui import workspace_menu as wsm

        menu_height = 3 + 6
        menu_width = 35
        menu_y, menu_x = (24 - menu_height) // 2, (80 - menu_width) // 2
        win = make_mock_win(menu_height, menu_width, menu_y, menu_x, [27])
        with mock.patch.object(wsm.curses, "newwin", return_value=win):
            result = wsm.show_workspace_menu(make_stdscr(), ["A", "B", "C"])
        self.assertIsNone(result)


@mock.patch("curses.color_pair", return_value=0)
class ConfirmationDialogClickTest(unittest.TestCase):
    def _dialog(self, keys):
        dialog_width, dialog_height = 60, 10
        dialog_y, dialog_x = (24 - 10) // 2, (80 - 60) // 2
        win = make_mock_win(dialog_height, dialog_width, dialog_y, dialog_x, keys)
        return win, dialog_x, dialog_y

    def test_click_yes(self, _):
        from mtop.ui import action_menu as am

        win, dialog_x, dialog_y = self._dialog([curses.KEY_MOUSE])
        click = (dialog_x + 2, dialog_y + 7, curses.BUTTON1_CLICKED)  # Yes row
        with (
            mock.patch.object(am.curses, "newwin", return_value=win),
            mock.patch.object(am, "mouse_event", return_value=click),
        ):
            self.assertTrue(am.show_confirmation_dialog(make_stdscr(), "job-1"))

    def test_click_no(self, _):
        from mtop.ui import action_menu as am

        win, dialog_x, dialog_y = self._dialog([curses.KEY_MOUSE])
        click = (dialog_x + 2, dialog_y + 8, curses.BUTTON1_CLICKED)  # No row
        with (
            mock.patch.object(am.curses, "newwin", return_value=win),
            mock.patch.object(am, "mouse_event", return_value=click),
        ):
            self.assertFalse(am.show_confirmation_dialog(make_stdscr(), "job-1"))


class JobRowClickTest(unittest.TestCase):
    """A click selects a job row; clicking the selected one opens its menu."""

    def setUp(self):
        import mtop.curses_app as app_mod

        self.app_mod = app_mod
        with (
            mock.patch.object(app_mod, "setup_colors"),
            mock.patch.object(app_mod.curses, "newwin"),
        ):
            self.monitor = app_mod.JobMonitor(make_stdscr())
        self.monitor.jobs_data = [
            {"job_name": "job-a"}, {"job_name": "job-b"}, {"job_name": "job-c"}
        ]
        self.monitor.screen = MagicMock()
        self.monitor.screen.job_row_at.return_value = 2
        self.monitor.screen.job_name_at.return_value = None

    def click(self):
        with mock.patch.object(self.app_mod, "show_action_menu") as menu:
            self.monitor.click_job_row_at(5, 9)
        return menu

    def test_click_on_an_unselected_row_only_selects_it(self):
        menu = self.click()
        self.assertEqual(self.monitor.selected_job, 2)
        menu.assert_not_called()

    def test_click_on_the_selected_row_opens_its_menu(self):
        self.monitor.selected_job = 2
        menu = self.click()
        self.assertEqual(self.monitor.selected_job, 2)
        self.assertEqual(menu.call_args[0][1], 2)

    def test_second_click_on_the_same_row_opens_it(self):
        self.click().assert_not_called()
        self.assertEqual(self.click().call_args[0][1], 2)

    def test_click_outside_any_row_changes_nothing(self):
        self.monitor.screen.job_row_at.return_value = None
        menu = self.click()
        self.assertEqual(self.monitor.selected_job, 0)
        menu.assert_not_called()

    def test_click_on_the_name_column_still_copies(self):
        self.monitor.screen.job_name_at.return_value = "job-c"
        with mock.patch.object(
            self.app_mod, "copy_to_clipboard", return_value=True
        ) as copy:
            self.monitor.click_job_row_at(5, 9)
        copy.assert_called_once_with("job-c")


if __name__ == "__main__":
    unittest.main()
