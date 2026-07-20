import unittest
import time
from unittest.mock import Mock, patch

from mtop.cloud import jobs
from mtop.cloud.jobs import (
    _fetch_queue_priorities,
    enrich_job_priorities,
    jobs_from_list_response,
)
from mtop.cloud.monitoring import (
    _build_match_filter,
    apply_display_status,
    reset_monitoring_cache,
)
from mtop.cloud import nodes
from mtop.cloud.nodes import _node_total_gpu, gpu_of, task_name


class CloudDataTest(unittest.TestCase):
    def test_jobs_response(self):
        jobs = [{"job_name": "job-1"}]
        self.assertEqual(jobs_from_list_response({"jobs": jobs}), (jobs, None))
        self.assertEqual(
            jobs_from_list_response({"error_message": "failed"}),
            ([], "failed"),
        )

    def test_priority_enrichment(self):
        jobs.reset_priority_cache()
        with jobs._priority_lock:
            jobs._priority_cache["queue-1"] = (
                time.time(),
                {
                    "job-id": {
                        "priority": "high",
                        "status": "Pending",
                        "in_queue": True,
                    }
                },
            )
        rows = [{"uid": "job-id", "queue_id": "queue-1"}]
        enrich_job_priorities(rows)
        self.assertEqual(rows[0]["priority_class"], "high")
        self.assertEqual(rows[0]["queue_status"], "Pending")
        self.assertTrue(rows[0]["in_queue"])
        rows[0]["status"] = "Pending"
        reset_monitoring_cache()
        apply_display_status(rows)
        self.assertEqual(rows[0]["display_status"], "Pending")
        with patch(
            "mtop.cloud.monitoring.get_jobs_starting",
            return_value={"job-name"},
        ):
            starting = [
                {
                    "job_name": "job-name",
                    "status": "Pending",
                    "queue_status": "Pending",
                }
            ]
            apply_display_status(starting)
            self.assertEqual(starting[0]["display_status"], "Starting")

    @patch("mtop.cloud.jobs.get_token", return_value="token")
    @patch("mtop.cloud.jobs.requests.get")
    def test_awaiting_queue_detection(self, request_get, _get_token):
        queue_response = Mock()
        queue_response.json.return_value = {
            "jobs": [
                {
                    "id": "job-id",
                    "name": "job-name",
                    "priority": "medium",
                    "status": "Pending",
                }
            ]
        }
        waiting_response = Mock()
        waiting_response.json.return_value = {
            "items": [
                {
                    "name": "job-name",
                    "type": "Job",
                    "status": "Pending",
                }
            ],
            "count": 1,
        }
        request_get.side_effect = [queue_response, waiting_response]

        metadata = _fetch_queue_priorities("queue-id")
        self.assertTrue(metadata["job-id"]["in_queue"])

    def test_node_helpers(self):
        self.assertEqual(gpu_of({"limits": {"gpu": "4"}}), 4)
        self.assertEqual(gpu_of({"limits": {"gpu": "bad"}}), 0)
        self.assertEqual(task_name({"job_name": "job-1"}), "job-1")
        self.assertEqual(task_name({"name": "notebook-0"}), "notebook")
        self.assertEqual(
            _node_total_gpu({"resource_usage": {"total": {"gpu": "8"}}}, 4),
            8,
        )
        self.assertEqual(_node_total_gpu({}, 4), 4)

    def test_monitoring_filter(self):
        value = _build_match_filter(
            extra_labels={"product_instance_name": "job-1"}
        )
        self.assertIn('product_instance_name="job-1"', value)
        self.assertTrue(value.startswith("mls_DCGM_FI_DEV_GPU_UTIL{"))

    @patch("mtop.cloud.nodes.list_workspace_notebooks")
    @patch("mtop.cloud.nodes.get_queue_notebooks")
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_cluster_snapshot(
        self,
        get_allocation_nodes,
        list_queues,
        get_queue_pods,
        get_queue_notebooks,
        list_workspace_notebooks,
    ):
        get_allocation_nodes.return_value = {
            "nodes": [
                {
                    "name": "node-1",
                    "queue": {"name": "owner"},
                    "resource_usage": {"total": {"gpu": 8}},
                }
            ]
        }
        list_queues.return_value = [
            {"id": "owner-id", "name": "owner"},
            {"id": "shared-id", "name": "shared"},
        ]
        list_workspace_notebooks.return_value = [
            {
                "uid": "nb-1",
                "name": "lab",
                "description": "#rnd #ID9995",
                "queue_name": "shared",
                "status": "running",
            },
            {
                "uid": "nb-2",
                "name": "paused-lab",
                "description": "",
                "queue_name": "owner",
                "status": "paused",
            }
        ]
        get_queue_notebooks.side_effect = lambda queue_id: (
            [
                {
                    "id": "nb-1",
                    "name": "lab-0",
                    "node_name": "node-1",
                    "queue_name": "shared",
                    "limits": {"gpu": 2},
                    "status": "running",
                }
            ]
            if queue_id == "shared-id"
            else []
        )
        get_queue_pods.side_effect = lambda queue_id: (
            [
                {
                    "id": "job-pod",
                    "job_name": "job-1",
                    "node_name": "node-1",
                    "queue_name": "owner",
                    "limits": {"gpu": 4},
                    "status": "Running",
                }
            ]
            if queue_id == "owner-id"
            else [
                {
                    "id": "nb-1",
                    "name": "lab-0",
                    "node_name": "node-1",
                    "queue_name": "shared",
                    "limits": {"gpu": 2},
                }
            ]
        )

        nodes.reset_cluster_cache()
        snapshot = nodes.get_cluster_snapshot(force=True)
        row = snapshot["nodes"][0]
        self.assertEqual(row["physical_used"], 6)
        self.assertEqual(row["reclaimable"], 2)
        self.assertEqual(row["effective_free"], 4)
        self.assertEqual(len(snapshot["jupyter"]), 2)
        self.assertEqual(
            snapshot["jupyter"][0]["description"],
            "#rnd #ID9995",
        )
        self.assertEqual(snapshot["jupyter"][1]["status"], "paused")
        self.assertIsNone(snapshot["jupyter"][1]["node"])


if __name__ == "__main__":
    unittest.main()
