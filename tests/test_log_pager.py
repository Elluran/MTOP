import unittest

from mtop.ui.logs_screen import LogPager


class LogPagerWrapTest(unittest.TestCase):
    def test_blank_line_wraps_to_single_empty_fragment(self):
        pager = LogPager(["   "])
        pager.set_width(80)
        self.assertEqual(pager.wrap_line(0), [""])

    def test_wrap_line_uses_width_minus_two(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        self.assertEqual(pager.wrap_line(0), ["abcd", "efgh", "ijkl"])

    def test_wrap_line_is_cached_until_width_changes(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        pager.wrap_line(0)
        self.assertIn(0, pager._cache)
        pager.set_width(6)
        self.assertIn(0, pager._cache)
        pager.set_width(20)
        self.assertEqual(pager._cache, {})

    def test_empty_input_does_not_crash(self):
        pager = LogPager([])
        pager.set_width(80)
        self.assertEqual(pager.lines, [""])
        self.assertEqual(pager.wrap_line(0), [""])
        self.assertEqual(pager.bottom_cursor(), (0, 0))


class LogPagerScrollTest(unittest.TestCase):
    def _pager(self):
        pager = LogPager(["a", "b", "c"])
        pager.set_width(80)
        return pager

    def test_advance_moves_across_lines(self):
        pager = self._pager()
        self.assertEqual(pager.advance((0, 0), 1), (1, 0))
        self.assertEqual(pager.advance((0, 0), 2), (2, 0))

    def test_advance_clamps_at_bottom(self):
        pager = self._pager()
        self.assertEqual(pager.advance((2, 0), 5), (2, 0))

    def test_rewind_moves_and_clamps_at_top(self):
        pager = self._pager()
        self.assertEqual(pager.rewind((2, 0), 1), (1, 0))
        self.assertEqual(pager.rewind((0, 0), 3), (0, 0))

    def test_advance_steps_through_fragments(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        self.assertEqual(pager.advance((0, 0), 1), (0, 1))
        self.assertEqual(pager.advance((0, 0), 10), (0, 2))

    def test_bottom_cursor_points_at_last_fragment(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        self.assertEqual(pager.bottom_cursor(), (0, 2))


class LogPagerViewTest(unittest.TestCase):
    def test_max_top_keeps_last_row_at_bottom(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        self.assertEqual(pager.max_top(2), (0, 1))

    def test_clamp_limits_cursor_to_max_top(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        self.assertEqual(pager.clamp((0, 2), 2), (0, 1))
        self.assertEqual(pager.clamp((0, 0), 2), (0, 0))

    def test_rows_from_limits_count_and_spans_lines(self):
        pager = LogPager(["a", "b", "c"])
        pager.set_width(80)
        self.assertEqual(pager.rows_from((0, 0), 2), [(0, "a"), (1, "b")])

    def test_rows_from_within_single_wrapped_line(self):
        pager = LogPager(["abcdefghijkl"])
        pager.set_width(6)
        self.assertEqual(pager.rows_from((0, 0), 2), [(0, "abcd"), (0, "efgh")])


if __name__ == "__main__":
    unittest.main()
