import time
import unittest
from unittest.mock import Mock, patch

from mtop.cloud import jobs, monitoring, nodes
from mtop.cloud.jobs import (
    _fetch_queue_priorities,
    enrich_job_priorities,
    jobs_from_list_response,
)
from mtop.cloud.monitoring import (
    MAX_EXPORT_RANGE_MS,
    _average_util_by_job,
    _build_match_filter,
    _duration_seconds,
    _group_job_windows,
    _parse_dt,
    _parse_export_metrics_response,
    apply_display_status,
    job_gpu_util_window,
    reset_monitoring_cache,
)
from mtop.cloud.nodes import (
    _node_total_gpu,
    _workload,
    _workspace_notebook_workload,
    gpu_of,
    task_name,
)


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
                        "try_count": 4,
                    }
                },
            )
        rows = [{"uid": "job-id", "queue_id": "queue-1"}]
        enrich_job_priorities(rows)
        self.assertEqual(rows[0]["priority_class"], "high")
        self.assertEqual(rows[0]["queue_status"], "Pending")
        self.assertTrue(rows[0]["in_queue"])
        self.assertEqual(rows[0]["try_count"], 4)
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

    @patch("mtop.cloud.jobs.get_token", return_value="token")
    @patch("mtop.cloud.jobs.requests.get")
    def test_try_count_joined_from_queue(self, request_get, _get_token):
        queue_response = Mock()
        queue_response.json.return_value = {
            "jobs": [
                {
                    "id": "job-id",
                    "name": "job-name",
                    "status": "Running",
                    "try_count": 6,
                }
            ]
        }
        request_get.side_effect = [queue_response]

        metadata = _fetch_queue_priorities("queue-id")
        self.assertEqual(metadata["job-id"]["try_count"], 6)
        self.assertEqual(metadata["job-name"]["try_count"], 6)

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


class MonitoringHelpersTest(unittest.TestCase):
    def test_parse_dt(self):
        self.assertIsNotNone(_parse_dt("2025-07-19T10:00:00+00:00"))
        self.assertIsNotNone(_parse_dt("2025-07-19T10:00:00Z"))
        self.assertIsNone(_parse_dt(""))
        self.assertIsNone(_parse_dt("not-a-date"))

    def test_duration_seconds(self):
        self.assertEqual(_duration_seconds("120s"), 120)
        self.assertEqual(_duration_seconds("120"), 120)
        self.assertEqual(_duration_seconds(300), 300)
        self.assertIsNone(_duration_seconds(""))
        self.assertIsNone(_duration_seconds("abc"))

    def test_job_gpu_util_window_pending_and_missing(self):
        self.assertIsNone(job_gpu_util_window({"status": "Running"}))
        self.assertIsNone(
            job_gpu_util_window(
                {"status": "Pending", "created_dt": "2025-07-19T10:00:00Z"}
            )
        )

    def test_job_gpu_util_window_completed_uses_completed_dt(self):
        window = job_gpu_util_window(
            {
                "status": "Completed",
                "created_dt": "2025-07-19T10:00:00+00:00",
                "completed_dt": "2025-07-19T10:30:00+00:00",
            }
        )
        self.assertIsNotNone(window)
        start_ms, end_ms = window
        self.assertEqual(end_ms - start_ms, 30 * 60 * 1000)

    def test_job_gpu_util_window_duration_fallback(self):
        window = job_gpu_util_window(
            {
                "status": "Failed",
                "created_dt": "2025-07-19T10:00:00+00:00",
                "duration": "600s",
            }
        )
        self.assertIsNotNone(window)
        start_ms, end_ms = window
        self.assertEqual(end_ms - start_ms, 600 * 1000)

    def test_group_job_windows_packs_and_splits(self):
        packed = _group_job_windows({"a": (0, 1000), "b": (2000, 3000)})
        self.assertEqual(len(packed), 1)
        self.assertEqual(set(packed[0]), {"a", "b"})

        split = _group_job_windows(
            {
                "a": (0, 1000),
                "b": (MAX_EXPORT_RANGE_MS + 5000, MAX_EXPORT_RANGE_MS + 6000),
            }
        )
        self.assertEqual(len(split), 2)

    def test_parse_export_metrics_response_filters_lines(self):
        text = "\n".join(
            [
                '{"metric": {"x": 1}, "values": [1], "timestamps": [1]}',
                "",
                "not json",
                '{"metric": {"x": 1}}',
            ]
        )
        series = _parse_export_metrics_response(text)
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]["values"], [1])

    def test_average_util_by_job_filters_by_window(self):
        series = [
            {
                "metric": {"product_instance_name": "job-1"},
                "timestamps": [100, 200, 300],
                "values": [10, 20, 30],
            },
            {
                "metric": {"product_instance_name": "job-unknown"},
                "timestamps": [100],
                "values": [99],
            },
        ]
        result = _average_util_by_job(series, {"job-1": (100, 200)})
        self.assertEqual(result, {"job-1": 15.0})

    def test_apply_display_status_marks_starting(self):
        reset_monitoring_cache()
        with monitoring._lock:
            monitoring._pod_cache.add("job-starting")
        try:
            jobs_list = [
                {"job_name": "job-starting", "status": "Pending"},
                {"job_name": "job-other", "status": "Pending"},
                {"job_name": "job-run", "status": "Running"},
            ]
            apply_display_status(jobs_list)
            self.assertEqual(jobs_list[0]["display_status"], "Starting")
            self.assertEqual(jobs_list[1]["display_status"], "Pending")
            self.assertEqual(jobs_list[2]["display_status"], "Running")
        finally:
            reset_monitoring_cache()


class NodesWorkloadTest(unittest.TestCase):
    def test_workload_field_mapping(self):
        item = {
            "id": "pod-1",
            "job_name": "job-1",
            "node_name": "node-1",
            "queue_name": "owner",
            "limits": {"gpu": "4"},
            "user_email": "user@example.com",
            "status": "Running",
            "description": "training run",
            "instance_type": "a100.8gpu",
        }
        workload = _workload(item, "Job", "fallback-queue")
        self.assertEqual(workload["id"], "pod-1")
        self.assertEqual(workload["kind"], "Job")
        self.assertEqual(workload["task"], "job-1")
        self.assertEqual(workload["node"], "node-1")
        self.assertEqual(workload["queue"], "owner")
        self.assertEqual(workload["gpu"], 4)
        # Jobs don't display a user; only Jupyter workloads keep it.
        self.assertIsNone(workload["user"])
        self.assertEqual(workload["status"], "Running")
        self.assertEqual(workload["description"], "training run")
        self.assertEqual(workload["instance_type"], "a100.8gpu")

        notebook = _workload(item, "Jupyter", "fallback-queue")
        self.assertEqual(notebook["user"], "user@example.com")

    def test_workload_uses_fallback_queue_and_defaults(self):
        workload = _workload({"uid": "u-1", "name": "nb-0"}, "Jupyter", "shared")
        self.assertEqual(workload["id"], "u-1")
        self.assertEqual(workload["task"], "nb")
        self.assertEqual(workload["queue"], "shared")
        self.assertEqual(workload["gpu"], 0)
        self.assertEqual(workload["user"], "—")
        self.assertEqual(workload["instance_type"], "—")

    def test_workspace_notebook_workload_mapping(self):
        workload = _workspace_notebook_workload(
            {
                "uid": "nb-1",
                "name": "lab",
                "queue_name": "shared",
                "author": "alice",
                "status": "running",
                "description": "#rnd",
                "instanceType": "cpu.small",
            }
        )
        self.assertEqual(workload["id"], "nb-1")
        self.assertEqual(workload["kind"], "Jupyter")
        self.assertEqual(workload["task"], "lab")
        self.assertIsNone(workload["node"])
        self.assertEqual(workload["gpu"], 0)
        self.assertEqual(workload["user"], "alice")
        self.assertEqual(workload["instance_type"], "cpu.small")

    def test_workspace_notebook_workload_creation_timestamp(self):
        workload = _workspace_notebook_workload(
            {"uid": "nb-1", "name": "lab", "creationTimestamp": 0}
        )
        self.assertTrue(workload["created_at"].startswith("1970-01-01T00:00:00"))

    def test_node_total_gpu_fallbacks(self):
        self.assertEqual(
            _node_total_gpu({"resource_usage": {"total": {"gpu": "8"}}}, 4), 8
        )
        self.assertEqual(_node_total_gpu({}, 4), 4)
        self.assertEqual(
            _node_total_gpu({"resource_usage": {"total": {}}}, 6), 6
        )


if __name__ == "__main__":
    unittest.main()
