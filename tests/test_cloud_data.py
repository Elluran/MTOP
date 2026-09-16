import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from mtop.cloud import jobs
from mtop.cloud.jobs import (
    _fetch_queue_priorities,
    api_statuses_for_selection,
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
from mtop.utils import reset_cached


class CloudDataTest(unittest.TestCase):
    def setUp(self):
        self._inv_dir = tempfile.TemporaryDirectory()
        self._inv_path = Path(self._inv_dir.name) / "inventory.json"
        self._disk_patcher = patch.object(
            nodes, "_inventory_disk_path", return_value=self._inv_path
        )
        self._disk_patcher.start()
        jobs_disk = patch("mtop.cloud.jobs_cache._path", return_value=Path(self._inv_dir.name) / "jobs.json")
        jobs_disk.start()
        self.addCleanup(jobs_disk.stop)
        self._queues_patcher = patch.object(nodes.cfg, "additional_queues", [])
        self._queues_patcher.start()
        nodes.reset_cluster_cache()

    def tearDown(self):
        self._disk_patcher.stop()
        self._queues_patcher.stop()
        nodes.reset_cluster_cache()
        self._inv_dir.cleanup()

    def test_disk_inventory_schema_rejects_legacy_partial_snapshot(self):
        scope = (nodes.cfg.workspace_id, nodes.cfg.allocation_id)
        self._inv_path.write_text(
            json.dumps(
                {
                    "workspace_id": scope[0],
                    "allocation_id": scope[1],
                    "saved_at": time.time(),
                    "inventory": {
                        "updated_at": time.time(),
                        "workloads": [{"node": "node-1", "gpu": 8}],
                    },
                }
            )
        )
        nodes.reset_cluster_cache()
        nodes._load_disk_inventory(scope)
        self.assertNotIn(scope, nodes._last_good_inventory)

        nodes._save_disk_inventory(
            scope,
            {
                "updated_at": time.time(),
                "workloads": [{"node": "node-1", "gpu": 8}],
            },
        )
        saved = json.loads(self._inv_path.read_text())
        self.assertEqual(
            saved["inventory"]["schema_version"],
            nodes._INVENTORY_SCHEMA_VERSION,
        )

    def test_jobs_response(self):
        jobs = [{"job_name": "job-1"}]
        self.assertEqual(jobs_from_list_response({"jobs": jobs}), (jobs, None))
        self.assertEqual(
            jobs_from_list_response({"error_message": "failed"}),
            ([], "failed"),
        )

    def test_api_status_selection_maps_display_only_statuses(self):
        self.assertEqual(
            api_statuses_for_selection({"Running", "Starting", "InQueue"}),
            ["Running", "Pending"],
        )
        self.assertEqual(
            api_statuses_for_selection(set(jobs.JOB_STATUSES) - {"ALL"}),
            [],
        )

    @patch("mtop.cloud.jobs.get_token", return_value="token")
    @patch("mtop.cloud.jobs.requests.get")
    def test_list_jobs_joins_every_page(self, request_get, _get_token):
        first = Mock(status_code=200)
        first.json.return_value = {
            "status": "ok",
            "count": 3,
            "jobs": [{"job_name": "job-1"}, {"job_name": "job-2"}],
        }
        second = Mock(status_code=200)
        second.json.return_value = {
            "status": "ok",
            "count": 3,
            "jobs": [{"job_name": "job-3"}],
        }
        request_get.side_effect = [first, second]
        reset_cached(jobs.list_jobs)
        response = jobs.list_jobs("key", "workspace", limit=2)
        self.assertEqual(response["count"], 3)
        self.assertEqual(
            [item["job_name"] for item in response["jobs"]],
            ["job-1", "job-2", "job-3"],
        )
        self.assertEqual(
            [call.kwargs["params"]["offset"] for call in request_get.call_args_list],
            [0, 2],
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

    @patch("mtop.cloud.monitoring.fetch_export_metrics_series")
    def test_monitoring_inventory_includes_foreign_owner_and_jupyter(self, fetch):
        fetch.return_value = [
            {
                "metric": {
                    "product_instance_type": "job",
                    "product_instance_name": "job-foreign",
                    "pod": "job-foreign-worker-0",
                    "node": "node-1",
                    "queue_id": "shared-id",
                    "queue_name": "shared",
                    "priority_class": "shared-medium",
                    "created_by": "other@team.ru",
                    "workspace": "other-workspace",
                    "workspace_id": "other-id",
                    "instance_type": "a100plus.4gpu.80vG",
                },
                "values": [1],
            },
            {
                "metric": {
                    "product_instance_type": "jupyter_server",
                    "product_instance_name": "foreign-lab",
                    "pod": "foreign-lab-0",
                    "node": "node-2",
                    "queue_name": "nnmusic-multi",
                    "created_by": "researcher@team.ru",
                    "workspace": "other-workspace",
                    "instance_type": "a100plus.1gpu.80vG",
                },
                "values": [1.0],
            },
            {
                "metric": {
                    "product_instance_type": "job",
                    "product_instance_name": "old-job",
                    "pod": "old-job-0",
                    "node": "node-3",
                },
                "values": [0],
            },
            {
                "metric": {
                    "product_instance_type": "job",
                    "product_instance_name": "stale-job",
                    "pod": "stale-job-0",
                    "node": "node-4",
                },
                "values": [1],
                "timestamps": [1],
            },
        ]
        workloads = nodes._fetch_monitoring_inventory(
            "allocation",
            notebook_by_name={
                "foreign-lab": {
                    "uid": "notebook-id",
                    "name": "foreign-lab",
                    "queue_id": "default-id",
                    "queue_name": "default",
                    "creationTimestamp": 1_700_000_000,
                }
            },
        )
        self.assertEqual(len(workloads), 2)
        job = next(item for item in workloads if item["kind"] == "Job")
        self.assertEqual(job["user"], "other@team.ru")
        self.assertEqual(job["gpu"], 4)
        self.assertEqual(job["queue"], "shared")
        self.assertEqual(job["priority_class"], "shared-medium")
        notebook = next(item for item in workloads if item["kind"] == "Jupyter")
        self.assertEqual(notebook["id"], "notebook-id")
        self.assertEqual(notebook["node"], "node-2")
        self.assertEqual(notebook["user"], "researcher@team.ru")
        self.assertEqual(notebook["queue"], "default")
        self.assertTrue(notebook["created_at"].startswith("2023-11-14T"))

    def test_monitoring_priority_enriches_workspace_jobs_only(self):
        scope = (nodes.cfg.workspace_id, nodes.cfg.allocation_id)
        with nodes._cluster_lock:
            nodes._inventory_cache[scope] = {
                "updated_at": time.time(),
                "workloads": [
                    {
                        "kind": "Job",
                        "task": "own-job",
                        "priority_class": "high",
                        "workspace_id": nodes.cfg.workspace_id,
                        "node": "node-1",
                    },
                    {
                        "kind": "Job",
                        "task": "foreign-job",
                        "priority_class": "low",
                        "workspace_id": "another-workspace",
                        "node": "node-2",
                    },
                ],
            }
        rows = [
            {"job_name": "own-job", "priority_class": None},
            {"job_name": "foreign-job", "priority_class": None},
        ]
        nodes.apply_monitoring_job_priorities(rows)
        self.assertEqual(rows[0]["priority_class"], "high")
        self.assertIsNone(rows[1]["priority_class"])

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes._fetch_monitoring_inventory")
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_snapshot_prefers_allocation_monitoring_over_queue_pods(
        self,
        get_allocation_nodes,
        fetch_monitoring,
        list_queues,
        get_queue_pods,
        _list_workspace_notebooks,
    ):
        get_allocation_nodes.return_value = {
            "nodes": [
                {
                    "name": "node-1",
                    "queue": {"id": "owner-id", "name": "owner"},
                    "resource_usage": {
                        "total": {"gpu": 8},
                        "allocated": {"gpu": 4},
                    },
                }
            ]
        }
        fetch_monitoring.return_value = [
            {
                "id": "foreign-pod",
                "kind": "Job",
                "task": "foreign-job",
                "node": "node-1",
                "queue": "owner",
                "gpu": 4,
                "user": "foreign@team.ru",
                "status": "Running",
                "description": "",
                "instance_type": "4gpu",
                "namespace": "foreign",
                "created_at": "",
            }
        ]
        nodes.remember_allocation_name("allocation")
        snapshot = nodes.get_cluster_snapshot(force=True)
        self.assertEqual(
            snapshot["nodes"][0]["workloads"][0]["user"],
            "foreign@team.ru",
        )
        self.assertFalse(snapshot["incomplete"])
        list_queues.assert_not_called()
        get_queue_pods.assert_not_called()

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes._fetch_monitoring_inventory", return_value=[])
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_monitoring_gap_is_recovered_from_cached_overlay_pods(
        self,
        get_allocation_nodes,
        _fetch_monitoring,
        list_queues,
        get_queue_pods,
        _list_workspace_notebooks,
    ):
        get_allocation_nodes.return_value = {
            "nodes": [
                {
                    "name": "node-1",
                    "queue": {"id": "owner-id", "name": "owner"},
                    "resource_usage": {
                        "total": {"gpu": 8},
                        "allocated": {"gpu": 8},
                    },
                }
            ]
        }
        list_queues.return_value = [
            {"id": "owner-id", "name": "owner"},
            {"id": "default-id", "name": "default"},
            {"id": "shared-id", "name": "shared"},
        ]

        def pods(queue_id):
            if queue_id != "default-id":
                return []
            return [
                {
                    "id": f"nb-{index}",
                    "name": f"lab-{index}-0",
                    "node_name": "node-1",
                    "queue_name": "default",
                    "user_email": "owner@team.ru",
                    "limits": {"gpu": 4},
                    "status": "Running",
                }
                for index in range(2)
            ]

        get_queue_pods.side_effect = pods
        nodes.remember_allocation_name("allocation")
        with patch.object(nodes.cfg, "queue_name", "owner"):
            first = nodes.get_cluster_snapshot(
                force=True,
                queue_names={"owner", "default", "shared"},
            )
            second = nodes.get_cluster_snapshot(
                force=True,
                queue_names={"owner", "default", "shared"},
            )

        row = first["nodes"][0]
        self.assertEqual(row["physical_used"], 8)
        self.assertEqual(row["external_gpu"], 0)
        self.assertEqual(len(row["workloads"]), 2)
        self.assertEqual({item["queue"] for item in row["workloads"]}, {"default"})
        self.assertEqual({item["user"] for item in row["workloads"]}, {"owner@team.ru"})
        self.assertEqual(first["inventory_source"], "monitoring+pods")
        self.assertEqual(first["jupyter"][0]["node_queue"], "owner")
        self.assertEqual(second["nodes"][0]["external_gpu"], 0)
        self.assertEqual(get_queue_pods.call_count, 3)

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
        self.assertEqual(len(snapshot["jupyter"]), 3)
        lab = next(item for item in snapshot["jupyter"] if item["task"] == "lab")
        self.assertEqual(lab["description"], "#rnd #ID9995")
        self.assertEqual(lab["node"], "node-1")
        self.assertTrue(
            any(item.get("task") == "orphan-lab" for item in snapshot["jupyter"])
        )
        paused = [item for item in snapshot["jupyter"] if item["status"] == "paused"]
        self.assertEqual(len(paused), 1)
        self.assertIsNone(paused[0]["node"])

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
        self.assertEqual(row["external_gpu"], 8)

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
        self.assertIn("429", second.get("error") or "")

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
        self.assertEqual(
            [call.args[0] for call in get_queue_pods.call_args_list],
            ["owner-id", "default-id"],
        )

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

    def test_occupancy_unclassified_remainder_stays_unknown(self):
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
        # Shared jobs can be placed on any owner queue in the allocation.  A
        # workspace-wide shared total cannot be assigned to these 36 nodes.
        self.assertEqual(occ["reclaimable"], 0)
        self.assertEqual(occ["used"], 288)
        self.assertEqual(occ["unknown"], 160)
        self.assertEqual(occ["jupyter_used"], 0)

    def test_refine_preserves_unknown_when_jobs_already_match(self):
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
        self.assertEqual(occ["unknown"], 22)
        self.assertEqual(occ["jupyter_used"], 18)

    def test_queue_hints_survive_restart_without_queue_list(self):
        hint = {
            "allocation_id": nodes.cfg.allocation_id,
            "queue_id": "shared-id",
            "queue_name": "shared",
        }
        nodes.remember_queue_hints([hint])
        nodes.reset_cluster_cache()
        with patch("mtop.cloud.nodes._get", side_effect=requests.ConnectionError("reset")) as get:
            queues = nodes.list_queues(nodes.cfg.allocation_id)
        self.assertEqual(queues, [{"id": "shared-id", "name": "shared"}])
        get.assert_called_once()

    def test_partial_queue_hints_do_not_suppress_discovery_of_shared(self):
        owner = {"id": "owner-id", "name": "owner"}
        shared = {"id": "shared-id", "name": "shared"}
        nodes.remember_queue_hints([{"queue_id": "owner-id", "queue_name": "owner"}])
        nodes.reset_cluster_cache()
        with patch.object(nodes, "_get", return_value={"queues": [owner, shared]}) as get:
            self.assertEqual(nodes.list_queues(nodes.cfg.allocation_id), [owner, shared])
            nodes.remember_queue_hints([{"queue_id": "owner-id", "queue_name": "owner"}])
            nodes.reset_cluster_cache()
            self.assertEqual(nodes.list_queues(nodes.cfg.allocation_id), [owner, shared])
            get.assert_called_once()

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
        with patch.object(nodes, "_save_disk_inventory") as save_inventory:
            with patch.object(nodes.cfg, "queue_name", "owner"):
                filled = nodes.attach_jobs_to_snapshot({"nodes": [dict(empty)]}, jobs)
                self.assertEqual(
                    filled["nodes"][0]["workloads"][0]["user"],
                    "amtarazanov",
                )
                get_job_nodes.assert_called_once_with("lm-mpi-job-1")
                get_job_nodes.reset_mock()
                filled = nodes.attach_jobs_to_snapshot(
                    {"nodes": [dict(empty)]}, jobs
                )
            save_inventory.assert_not_called()
        self.assertEqual(filled["nodes"][0]["workloads"][0]["user"], "amtarazanov")
        get_job_nodes.assert_not_called()


if __name__ == "__main__":
    unittest.main()
