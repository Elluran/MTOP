import unittest
from unittest import mock

from helpers import make_stdscr

from mtop.ui import job_list
from mtop.ui.job_list import (
    ALL_COLUMNS,
    draw_job_list,
    format_created_dt,
    format_gpu_util,
    format_try_count,
    header_text,
    node_tree_lines,
    priority_symbol,
    resolve_columns,
    seconds_to_dhm,
    table_fits,
)


class JobListTest(unittest.TestCase):
    def test_priority_symbols(self):
        self.assertEqual(priority_symbol("high"), "H")
        self.assertEqual(priority_symbol("medium"), "M")
        self.assertEqual(priority_symbol("shared-medium"), "M")
        self.assertEqual(priority_symbol("low"), "L")
        self.assertEqual(priority_symbol("shared-low"), "L")
        self.assertEqual(priority_symbol(None), "?")
        self.assertEqual(priority_symbol(""), "?")
        self.assertEqual(priority_symbol("unknown"), "?")

    def test_duration(self):
        self.assertEqual(seconds_to_dhm("90061s"), "01:01:01")
        self.assertEqual(seconds_to_dhm(90061), "01:01:01")
        self.assertEqual(seconds_to_dhm("0s"), "00:00:00")
        self.assertEqual(seconds_to_dhm(None), "—")
        self.assertEqual(seconds_to_dhm("invalid"), "—")

    def test_node_tree(self):
        self.assertEqual(
            node_tree_lines(
                "job-1",
                {"job-1", "job-2"},
                {"nodes": ["node-2", "node-1"]},
            ),
            ["├─ node-1", "└─ node-2"],
        )
        self.assertEqual(
            node_tree_lines("job-1", {"job-2"}, {"nodes": ["node-1"]}),
            [],
        )

    def test_node_tree_dedupes_and_sorts(self):
        self.assertEqual(
            node_tree_lines(
                "job-1",
                {"job-1"},
                {"nodes": ["node-b", "node-a", "node-b"]},
            ),
            ["├─ node-a", "└─ node-b"],
        )

    def test_node_tree_loading_and_error(self):
        self.assertEqual(
            node_tree_lines("job-1", {"job-1"}, {"loading": True}),
            ["└─ Loading nodes..."],
        )
        self.assertEqual(
            node_tree_lines("job-1", {"job-1"}, {"error": "boom"}),
            ["└─ Nodes unavailable: boom"],
        )

    def test_node_tree_empty_nodes(self):
        self.assertEqual(
            node_tree_lines("job-1", {"job-1"}, {"nodes": []}),
            ["└─ No assigned nodes"],
        )
        self.assertEqual(
            node_tree_lines("job-1", {"job-1"}, {}),
            ["└─ No assigned nodes"],
        )

    def test_format_created_dt(self):
        self.assertEqual(
            format_created_dt("2025-07-19T10:55:59Z"),
            "2025-07-19 13:55:59",
        )
        self.assertEqual(format_created_dt(""), "")
        self.assertEqual(format_created_dt("not-a-date"), "not-a-date")

    def test_format_gpu_util(self):
        self.assertEqual(format_gpu_util(50), "50%")
        self.assertEqual(format_gpu_util(0), "0%")
        self.assertEqual(format_gpu_util(150), "100%")
        self.assertEqual(format_gpu_util(100), "100%")
        self.assertEqual(format_gpu_util(None), "?")
        self.assertEqual(format_gpu_util(50, pending=True), "..")

    def test_format_try_count(self):
        self.assertEqual(format_try_count(1), "1")
        self.assertEqual(format_try_count("38"), "38")
        self.assertEqual(format_try_count(None), "?")
        self.assertEqual(format_try_count("n/a"), "?")

    def test_retry_column_width_follows_content(self):
        def re_width(try_counts):
            stdscr = make_stdscr(height=40, width=200)
            jobs = [{"job_name": f"job-{i}", "try_count": t}
                    for i, t in enumerate(try_counts)]
            # No curses screen here, so color_pair() would raise.
            with mock.patch.object(job_list.curses, "color_pair", return_value=0):
                _, _, header_spans = draw_job_list(
                    stdscr, jobs, 0, columns=["Re"]
                )
            header, _row, start_x, end_x = header_spans[0]
            self.assertEqual(header, "Re")
            return end_x - start_x

        self.assertEqual(re_width([1, 2]), 2)  # never narrower than "Re"
        self.assertEqual(re_width([1, 38]), 2)
        self.assertEqual(re_width([1, 100]), 3)
        self.assertEqual(re_width([None]), 2)

    def test_table_fits(self):
        headers = ["A", "B"]
        col_widths = {"A": 5, "B": 5}
        self.assertTrue(table_fits(20, 10, headers, col_widths))
        self.assertFalse(table_fits(5, 10, headers, col_widths))
        self.assertFalse(table_fits(20, 3, headers, col_widths))

    def test_header_text_marks_the_sort_column(self):
        self.assertEqual(header_text("Status", 10), "Status")
        self.assertEqual(header_text("Status", 10, False), "Status\u25b2")
        self.assertEqual(header_text("Status", 10, True), "Status\u25bc")

    def test_header_text_fits_the_arrow_into_a_tight_column(self):
        # "GPUs" fills its 4-cell column, so the arrow takes the last cell.
        self.assertEqual(header_text("GPUs", 4, True), "GPU\u25bc")
        self.assertEqual(header_text("Instance Type", 6), "Instan")

    def test_resolve_columns_defaults_to_all(self):
        self.assertEqual(resolve_columns(None), ALL_COLUMNS)
        self.assertEqual(resolve_columns([]), ALL_COLUMNS)
        self.assertEqual(resolve_columns(["Bogus"]), ALL_COLUMNS)

    def test_resolve_columns_filters_and_orders(self):
        self.assertEqual(
            resolve_columns(["Queue", "Job Name", "Bogus"]),
            ["Job Name", "Queue"],
        )
        self.assertEqual(
            resolve_columns(list(reversed(ALL_COLUMNS))),
            ALL_COLUMNS,
        )


if __name__ == "__main__":
    unittest.main()
