import unittest

from mtop.ui.job_list import node_tree_lines, priority_symbol, seconds_to_dhm


class JobListTest(unittest.TestCase):
    def test_priority_symbols(self):
        self.assertEqual(priority_symbol("high"), "H")
        self.assertEqual(priority_symbol("medium"), "M")
        self.assertEqual(priority_symbol("shared-medium"), "M")
        self.assertEqual(priority_symbol("low"), "L")
        self.assertEqual(priority_symbol("shared-low"), "L")
        self.assertEqual(priority_symbol(None), "?")

    def test_duration(self):
        self.assertEqual(seconds_to_dhm("90061s"), "01:01:01")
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


if __name__ == "__main__":
    unittest.main()
