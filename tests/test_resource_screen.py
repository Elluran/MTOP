import unittest

from mtop.ui.resource_screen import (
    _filter_jupyter,
    _filter_nodes,
    jupyter_visible,
    prepare_node_row,
)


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

    def test_node_filter_by_overlay_queue(self):
        rows = [
            {
                "node": "node-1",
                "queue": "owner",
                "physical_used": 4,
                "total": 8,
                "workloads": [
                    {
                        "kind": "Jupyter",
                        "task": "lab",
                        "user": "user",
                        "queue": "default",
                    }
                ],
            },
            {
                "node": "node-2",
                "queue": "owner",
                "physical_used": 8,
                "total": 8,
                "workloads": [
                    {"kind": "Job", "task": "train", "user": "user", "queue": "owner"}
                ],
            },
        ]
        self.assertEqual(
            [
                row["node"]
                for row in _filter_nodes(rows, "", "all", "ALL", "default")
            ],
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


class NodeWorkloadPrepTest(unittest.TestCase):
    def test_foreign_job_stays_visible(self):
        row = {
            "node": "node-1",
            "queue": "owner",
            "external_gpu": 0,
            "workloads": [
                {
                    "kind": "Job",
                    "task": "lm-mpi-job-other",
                    "user": "other@team.ru",
                    "gpu": 4,
                    "queue": "owner",
                    "status": "Running",
                }
            ],
        }
        prepared = prepare_node_row(row, job_labels={"lm-mpi-job-ours": "ours"})
        self.assertEqual(len(prepared["workloads"]), 1)
        self.assertTrue(prepared["workloads"][0]["foreign"])
        self.assertEqual(prepared["workloads"][0]["user"], "other@team.ru")
        self.assertEqual(prepared["external_gpu"], 0)

    def test_job_owner_from_description_not_submitter(self):
        row = {
            "node": "node-1",
            "queue": "owner",
            "workloads": [
                {
                    "kind": "Job",
                    "task": "lm-mpi-job-ours",
                    "user": "oalenovikov@sberbank.ru",
                    "user_email": "oalenovikov@sberbank.ru",
                    "gpu": 2,
                    "queue": "owner",
                    "status": "Running",
                }
            ],
        }
        prepared = prepare_node_row(
            row,
            job_labels={
                "lm-mpi-job-ours": "RNDWAVE | yvlakorovina | bench | #rnd"
            },
            job_authors={"lm-mpi-job-ours": "N/A"},
        )
        self.assertEqual(prepared["workloads"][0]["user"], "yvlakorovina")
        self.assertFalse(prepared["workloads"][0]["foreign"])

    def test_known_job_gets_label(self):
        row = {
            "node": "node-1",
            "queue": "owner",
            "workloads": [
                {
                    "kind": "Job",
                    "task": "lm-mpi-job-ours",
                    "user": "me@team.ru",
                    "gpu": 2,
                    "queue": "owner",
                    "status": "Running",
                }
            ],
        }
        prepared = prepare_node_row(
            row, job_labels={"lm-mpi-job-ours": "train"}
        )
        self.assertFalse(prepared["workloads"][0]["foreign"])
        self.assertEqual(
            prepared["workloads"][0]["display_task"],
            "train (lm-mpi-job-ours)",
        )

    def test_jupyter_on_owner_node_is_visible(self):
        allowed = {"owner"}
        owner_nodes = {"node-1"}
        overlay = {
            "task": "lab",
            "queue": "default",
            "node": "node-1",
            "user": "other@team.ru",
        }
        self.assertTrue(jupyter_visible(overlay, allowed, owner_nodes))
        elsewhere = dict(overlay, node="other-node")
        self.assertFalse(jupyter_visible(elsewhere, allowed, owner_nodes))
        own_queue = dict(overlay, queue="owner", node=None)
        self.assertTrue(jupyter_visible(own_queue, allowed, owner_nodes))


if __name__ == "__main__":
    unittest.main()
