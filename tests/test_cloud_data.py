import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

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
from mtop.cloud.nodes import _node_allocated_gpu, _node_total_gpu, gpu_of, owner_label, task_name


class CloudDataTest(unittest.TestCase):
    def setUp(self):
        self._inv_dir = tempfile.TemporaryDirectory()
        self._inv_path = Path(self._inv_dir.name) / "inventory.json"
        self._disk_patcher = patch.object(
            nodes, "_inventory_disk_path", return_value=self._inv_path
        )
        self._disk_patcher.start()
        nodes.reset_cluster_cache()

    def tearDown(self):
        self._disk_patcher.stop()
        nodes.reset_cluster_cache()
        self._inv_dir.cleanup()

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
            task_name({"name": "sinta-full-duplex-sr008-5"}),
            "sinta-full-duplex-sr008-5",
        )
        self.assertEqual(
            task_name({"name": "sinta-full-duplex-sr008-5-0"}),
            "sinta-full-duplex-sr008-5",
        )
        self.assertEqual(
            _node_total_gpu({"resource_usage": {"total": {"gpu": "8"}}}, 4),
            8,
        )
        self.assertEqual(_node_total_gpu({}, 4), 4)
        self.assertEqual(
            _node_allocated_gpu(
                {
                    "resource_usage": {
                        "allocated": {"gpu": 6},
                        "total": {"gpu": 8},
                        "available": {"gpu": 2},
                    }
                }
            ),
            6,
        )
        self.assertEqual(
            _node_allocated_gpu(
                {"resource_usage": {"total": {"gpu": 8}, "available": {"gpu": 3}}}
            ),
            5,
        )

    def test_occupancy_includes_overlay_workloads(self):
        rows = [
            {
                "queue": "owner",
                "physical_used": 8,
                "total": 8,
                "reclaimable": 2,
                "workloads": [
                    {"kind": "Job", "gpu": 4, "queue": "owner"},
                    {"kind": "Jupyter", "gpu": 4, "queue": "default"},
                ],
            }
        ]
        occ = nodes.occupancy_from_rows(rows, "owner")
        self.assertEqual(occ["used"], 8)
        self.assertEqual(occ["jobs_used"], 4)
        self.assertEqual(occ["jupyter_used"], 4)
        names = nodes.occupancy_queue_names("owner")
        self.assertIn("owner", names)
        self.assertIn("shared", names)
        self.assertIn("default", names)

    def test_owner_label_prefers_description_login(self):
        self.assertEqual(
            owner_label(
                {"user_email": "oalenovikov@sberbank.ru"},
                description="| RNDWAVE | yvlakorovina | Full-Duplex-Bench | test",
            ),
            "yvlakorovina",
        )
        self.assertEqual(
            owner_label(
                {"user_email": "amtarazanov@sberbank.ru"},
                description="RNDWAVE | amtarazanov | KAME training | #rnd",
                author="N/A",
            ),
            "amtarazanov@sberbank.ru",
        )
        self.assertEqual(
            owner_label(
                {"user_email": "submitter@sberbank.ru"},
                author="owner@sberbank.ru",
            ),
            "owner@sberbank.ru",
        )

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
            },
            {
                "uid": "nb-orphan",
                "name": "orphan-lab",
                "description": "",
                "queue_name": "owner",
                "status": "running",
            },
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
        self.assertEqual(snapshot["jupyter"][0]["node"], "node-1")
        self.assertEqual(snapshot["jupyter"][1]["status"], "paused")
        self.assertIsNone(snapshot["jupyter"][1]["node"])
        self.assertFalse(
            any(item.get("task") == "orphan-lab" for item in snapshot["jupyter"])
        )

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_notebooks")
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_cluster_snapshot_default_jupyter(
        self,
        get_allocation_nodes,
        list_queues,
        get_queue_pods,
        get_queue_notebooks,
        _list_workspace_notebooks,
    ):
        notebook = {
            "id": "nb-default",
            "name": "lab-from-default-0",
            "node_name": "node-1",
            "queue_name": "default",
            "user_email": "other@team.ru",
            "limits": {"gpu": 4},
            "status": "running",
        }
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
            {"id": "default-id", "name": "default"},
        ]
        get_queue_notebooks.side_effect = lambda queue_id: (
            [notebook] if queue_id == "default-id" else []
        )
        get_queue_pods.side_effect = lambda queue_id: (
            [notebook] if queue_id == "default-id" else []
        )
        nodes.reset_cluster_cache()
        snapshot = nodes.get_cluster_snapshot(
            force=True,
            queue_names=nodes.occupancy_queue_names("owner"),
        )
        row = snapshot["nodes"][0]
        self.assertEqual(row["physical_used"], 4)
        self.assertEqual(row["reclaimable"], 0)
        self.assertEqual(row["workloads"][0]["user"], "other@team.ru")
        occ = nodes.occupancy_from_rows(
            [r for r in snapshot["nodes"] if r["queue"] == "owner"],
            "owner",
        )
        self.assertEqual(occ["used"], 4)
        self.assertEqual(occ["jupyter_used"], 4)
        self.assertEqual(row["workloads"][0]["kind"], "Jupyter")

    @patch("mtop.cloud.nodes.list_workspace_notebooks")
    @patch("mtop.cloud.nodes.get_queue_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_default_jupyter_with_job_name_is_still_jupyter(
        self,
        get_allocation_nodes,
        list_queues,
        get_queue_pods,
        _get_queue_notebooks,
        list_workspace_notebooks,
    ):
        list_workspace_notebooks.return_value = [
            {
                "uid": "ws-nb",
                "name": "team-lab",
                "queue_name": "default",
                "status": "running",
                "author": "other@team.ru",
            }
        ]
        pod = {
            "id": "pod-nb",
            "job_name": "team-lab",
            "name": "team-lab-0",
            "node_name": "node-1",
            "queue_name": "default",
            "user_email": "other@team.ru",
            "limits": {"gpu": 2},
            "status": "running",
        }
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
            {"id": "default-id", "name": "default"},
        ]
        get_queue_pods.side_effect = lambda queue_id: (
            [pod] if queue_id == "default-id" else []
        )
        snapshot = nodes.get_cluster_snapshot(
            force=True,
            queue_names=nodes.occupancy_queue_names("owner"),
        )
        jupyter = snapshot["jupyter"]
        self.assertEqual(len(jupyter), 1)
        self.assertEqual(jupyter[0]["kind"], "Jupyter")
        self.assertEqual(jupyter[0]["node"], "node-1")
        self.assertEqual(snapshot["nodes"][0]["workloads"][0]["user"], "other@team.ru")

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods", return_value=[])
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_cluster_snapshot_allocated_without_pods(
        self,
        get_allocation_nodes,
        list_queues,
        _get_queue_pods,
        _get_queue_notebooks,
        _list_workspace_notebooks,
    ):
        get_allocation_nodes.return_value = {
            "nodes": [
                {
                    "name": "node-1",
                    "queue": {"name": "owner"},
                    "resource_usage": {
                        "total": {"gpu": 8},
                        "allocated": {"gpu": 8},
                        "available": {"gpu": 0},
                    },
                }
            ]
        }
        list_queues.return_value = [{"id": "owner-id", "name": "owner"}]
        nodes.reset_cluster_cache()
        snapshot = nodes.get_cluster_snapshot(force=True)
        row = snapshot["nodes"][0]
        self.assertEqual(row["physical_used"], 8)
        self.assertEqual(row["external_gpu"], 0)

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_snapshot_keeps_workloads_after_429(
        self,
        get_allocation_nodes,
        list_queues,
        get_queue_pods,
        _get_queue_notebooks,
        _list_workspace_notebooks,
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
        list_queues.return_value = [{"id": "owner-id", "name": "owner"}]
        get_queue_pods.return_value = [
            {
                "id": "job-pod",
                "job_name": "job-1",
                "node_name": "node-1",
                "queue_name": "owner",
                "limits": {"gpu": 4},
                "status": "Running",
            }
        ]
        nodes.reset_cluster_cache()
        first = nodes.get_cluster_snapshot(force=True)
        self.assertEqual(first["nodes"][0]["physical_used"], 4)
        list_queues.side_effect = requests.exceptions.HTTPError(
            "429 Too Many Requests"
        )
        second = nodes.get_cluster_snapshot(force=True)
        self.assertEqual(second["nodes"][0]["physical_used"], 4)
        self.assertEqual(second["nodes"][0]["workloads"][0]["task"], "job-1")
        self.assertIn("429", second["error"] or "")

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_429_skips_remaining_queues_keeps_owner_pods(
        self,
        get_allocation_nodes,
        list_queues,
        get_queue_pods,
        _get_queue_notebooks,
        _list_workspace_notebooks,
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
            {"id": "default-id", "name": "default"},
        ]

        def pods(queue_id):
            if queue_id == "owner-id":
                return [
                    {
                        "id": "job-pod",
                        "job_name": "job-1",
                        "node_name": "node-1",
                        "queue_name": "owner",
                        "user_email": "other@team.ru",
                        "limits": {"gpu": 4},
                        "status": "Running",
                    }
                ]
            raise requests.exceptions.HTTPError("429 Too Many Requests")

        get_queue_pods.side_effect = pods
        with patch.object(nodes.cfg, "queue_name", "owner"):
            snapshot = nodes.get_cluster_snapshot(
                force=True, queue_names={"owner", "shared", "default"}
            )
        row = snapshot["nodes"][0]
        self.assertEqual(row["workloads"][0]["user"], "other@team.ru")
        self.assertEqual(get_queue_pods.call_count, 2)

    def test_occupancy_shared_is_not_counted_twice(self):
        rows = [
            {
                "queue": "owner",
                "physical_used": 8,
                "total": 8,
                "reclaimable": 2,
                "external_gpu": 0,
                "workloads": [
                    {"kind": "Job", "gpu": 4, "queue": "owner"},
                    {"kind": "Job", "gpu": 2, "queue": "shared"},
                    {"kind": "Jupyter", "gpu": 2, "queue": "default"},
                ],
            }
        ]
        occ = nodes.occupancy_from_rows(rows, "owner")
        self.assertEqual(occ["jobs_used"], 4)
        self.assertEqual(occ["jupyter_used"], 2)
        self.assertEqual(occ["reclaimable"], 2)
        self.assertEqual(
            occ["jobs_used"] + occ["jupyter_used"] + occ["reclaimable"],
            occ["used"],
        )

    def test_occupancy_empty_pods_is_unknown_not_other(self):
        rows = [
            {
                "queue": "owner",
                "physical_used": 8,
                "total": 8,
                "reclaimable": 0,
                "allocated": 8,
                "external_gpu": 0,
                "workloads": [],
            }
        ] * 36
        occ = nodes.occupancy_from_rows(rows, "owner")
        self.assertEqual(occ["used"], 288)
        self.assertEqual(occ["jobs_used"], 0)
        self.assertEqual(occ["unknown"], 288)
        occ = nodes.refine_occupancy(
            occ,
            [
                {"queue_name": "owner", "status": "Running", "gpu_count": 48},
                {"queue_name": "owner", "status": "Running", "gpu_count": 48},
                {"queue_name": "owner", "status": "Running", "gpu_count": 32},
                {"queue_name": "shared", "status": "Running", "gpu_count": 120},
            ],
        )
        self.assertEqual(occ["jobs_used"], 128)
        self.assertEqual(occ["reclaimable"], 120)
        self.assertEqual(occ["used"], 288)
        self.assertEqual(occ["unknown"], 0)
        self.assertEqual(occ["jupyter_used"], 40)

    def test_refine_folds_leftover_when_jobs_already_match(self):
        occ = {
            "queue": "owner",
            "used": 288,
            "total": 288,
            "jobs_used": 128,
            "jupyter_used": 18,
            "reclaimable": 120,
            "unknown": 142,
            "external": 0,
        }
        occ = nodes.refine_occupancy(
            occ,
            [
                {"queue_name": "owner", "status": "Running", "gpu_count": 128},
                {"queue_name": "shared", "status": "Running", "gpu_count": 120},
            ],
        )
        self.assertEqual(occ["jobs_used"], 128)
        self.assertEqual(occ["reclaimable"], 120)
        self.assertEqual(occ["unknown"], 0)
        self.assertEqual(occ["jupyter_used"], 40)

    def test_apply_job_node_map_fills_empty_who(self):
        rows = [
            {
                "node": "hpcsrv-1",
                "physical_used": 8,
                "total": 8,
                "workloads": [],
            }
        ]
        filled = nodes.apply_job_node_map(
            rows,
            [
                {
                    "job_name": "lm-mpi-job-1",
                    "status": "Running",
                    "gpu_count": 8,
                    "job_desc": "RNDWAVE | amtarazanov | train",
                }
            ],
            {"lm-mpi-job-1": ["hpcsrv-1"]},
        )
        self.assertEqual(filled[0]["workloads"][0]["user"], "amtarazanov")

    @patch("mtop.cloud.jobs.get_job_nodes")
    def test_attach_jobs_fills_who_when_pods_empty(self, get_job_nodes):
        get_job_nodes.return_value = ["hpcsrv-1"]
        empty = {
            "node": "hpcsrv-1",
            "queue": "owner",
            "physical_used": 8,
            "total": 8,
            "workloads": [],
        }
        jobs = [
            {
                "job_name": "lm-mpi-job-1",
                "status": "Running",
                "gpu_count": 8,
                "queue_name": "owner",
                "job_desc": "RNDWAVE | amtarazanov | train",
            }
        ]
        with patch.object(nodes.cfg, "queue_name", "owner"):
            filled = nodes.attach_jobs_to_snapshot({"nodes": [dict(empty)]}, jobs)
            self.assertEqual(filled["nodes"][0]["workloads"][0]["user"], "amtarazanov")
            get_job_nodes.assert_called_once_with("lm-mpi-job-1")
            get_job_nodes.reset_mock()
            filled = nodes.attach_jobs_to_snapshot({"nodes": [dict(empty)]}, jobs)
        self.assertEqual(filled["nodes"][0]["workloads"][0]["user"], "amtarazanov")
        get_job_nodes.assert_not_called()


if __name__ == "__main__":
    unittest.main()
