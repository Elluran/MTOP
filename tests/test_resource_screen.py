import unittest

from mtop.ui.resource_screen import _filter_jupyter, _filter_nodes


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

if __name__ == "__main__":
    unittest.main()
