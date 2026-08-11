import unittest

from mtop.ui.resource_screen import _filter_jupyter, _filter_nodes, _row_at


class ResourceFilterTest(unittest.TestCase):
    def test_node_filters(self):
        rows = [
            {
                "node": "node-1",
                "queue": "owner",
                "physical_used": 4,
                "total": 8,
                "workloads": [
                    {"kind": "Job", "task": "train", "user": "user"}
                ],
            },
            {
                "node": "node-2",
                "queue": "owner",
                "physical_used": 0,
                "total": 8,
                "workloads": [],
            },
        ]
        self.assertEqual(
            [row["node"] for row in _filter_nodes(rows, "", "busy", "ALL", "ALL")],
            ["node-1"],
        )
        self.assertEqual(
            [row["node"] for row in _filter_nodes(rows, "", "free", "ALL", "ALL")],
            ["node-2"],
        )
        self.assertEqual(
            [
                row["node"]
                for row in _filter_nodes(rows, "", "partial", "ALL", "ALL")
            ],
            ["node-1"],
        )
        self.assertEqual(
            [row["node"] for row in _filter_nodes(rows, "train", "all", "Job", "owner")],
            ["node-1"],
        )

    def test_jupyter_filters(self):
        rows = [
            {
                "task": "active",
                "status": "Running",
                "node": "node-1",
                "queue": "owner",
                "user": "user",
                "instance_type": "a100",
                "description": "experiments",
            },
            {
                "task": "paused",
                "status": "paused",
                "node": "node-2",
                "queue": "owner",
                "user": "user",
                "instance_type": "a100",
            },
        ]
        self.assertEqual(
            [
                row["task"]
                for row in _filter_jupyter(rows, "", True, "ALL")
            ],
            ["active"],
        )
        self.assertEqual(
            [
                row["task"]
                for row in _filter_jupyter(rows, "", False, "ALL")
            ],
            ["active", "paused"],
        )
        self.assertEqual(
            [
                row["task"]
                for row in _filter_jupyter(rows, "experiments", False, "ALL")
            ],
            ["active"],
        )

class RowHitTestTest(unittest.TestCase):
    # A 20-row terminal with the table at row 4 shows 14 rows (4+1 .. 4+14).
    START = 4
    HEIGHT = 20

    def _row_at(self, click_y, selected=0, row_count=50):
        return _row_at(click_y, selected, row_count, self.START, self.HEIGHT)

    def test_first_drawn_row_is_below_the_header(self):
        self.assertIsNone(self._row_at(self.START))
        self.assertEqual(self._row_at(self.START + 1), 0)
        self.assertEqual(self._row_at(self.START + 14), 13)

    def test_click_below_the_table_is_ignored(self):
        self.assertIsNone(self._row_at(self.START + 15))

    def test_scrolled_table_maps_to_the_visible_window(self):
        # Selecting row 20 scrolls the window down to rows 7..20.
        self.assertEqual(self._row_at(self.START + 1, selected=20), 7)
        self.assertEqual(self._row_at(self.START + 14, selected=20), 20)

    def test_click_past_the_last_row_is_ignored(self):
        self.assertIsNone(self._row_at(self.START + 4, row_count=3))
        self.assertEqual(self._row_at(self.START + 3, row_count=3), 2)


if __name__ == "__main__":
    unittest.main()
