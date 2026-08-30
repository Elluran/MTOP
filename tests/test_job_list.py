import unittest

from mtop.curses_app import jobs_near_selection
from mtop.text_utils import wrap_hyphenated
from mtop.ui.job_list import (
    format_created_short,
    node_tree_lines,
    priority_symbol,
    sep_after,
    table_row_width,
)


class JobListTest(unittest.TestCase):
    def test_monitoring_window_tracks_selection(self):
        jobs = list(range(200))
        self.assertEqual(jobs_near_selection(jobs, 0, 20), list(range(20)))
        self.assertEqual(jobs_near_selection(jobs, 100, 20), list(range(90, 110)))
        self.assertEqual(jobs_near_selection(jobs, 199, 20), list(range(180, 200)))

    def test_priority_symbols(self):
        self.assertEqual(priority_symbol("high"), "H")
        self.assertEqual(priority_symbol("medium"), "M")
        self.assertEqual(priority_symbol("shared-medium"), "M")
        self.assertEqual(priority_symbol("low"), "L")
        self.assertEqual(priority_symbol("shared-low"), "L")
        self.assertEqual(priority_symbol(None), "—")

    def test_wrap_job_name_keeps_full_name(self):
        name = "lm-mpi-job-f3249866-aba3-4cf1-9072-1b198839f3ff"
        lines = wrap_hyphenated(name, 24)
        self.assertEqual("-".join(lines), name)
        self.assertTrue(all(len(line) <= 24 for line in lines))
        self.assertEqual(lines, ["lm-mpi-job-f3249866-aba3", "4cf1-9072-1b198839f3ff"])
        self.assertEqual(wrap_hyphenated("short", 24), ["short"])

    def test_table_separators(self):
        self.assertEqual(sep_after("Job Name"), "  │ ")
        self.assertEqual(sep_after("Status"), " │ ")
        headers = ["Job Name", "Status", "P"]
        widths = {"Job Name": 24, "Status": 10, "P": 2}
        # 24 + extra sep + 10 + normal sep + 2
        self.assertEqual(table_row_width(headers, widths), 24 + 4 + 10 + 3 + 2)

    def test_format_created_short(self):
        self.assertEqual(
            format_created_short("2026-08-28T09:04:09Z"),
            "08-28 12:04",
        )
        self.assertEqual(format_created_short(""), "")
        self.assertEqual(format_created_short("not-a-date"), "not-a-date")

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


if __name__ == "__main__":
    unittest.main()
