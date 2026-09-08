import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import toml

from mtop.cloud import nodes
from mtop.config import Config, config as cfg
from mtop.curses_app import JobMonitor
from mtop.tg import service


class QueueScopeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config_path = Path(directory.name) / "config.toml"
        for name, value in (
            ("queue_name", "owner"),
            ("additional_queues", ["audio-editing"]),
            ("config_path", self.config_path),
        ):
            patcher = patch.object(cfg, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        nodes.reset_cluster_cache()
        self.addCleanup(nodes.reset_cluster_cache)

    def test_saved_scope_resets_additional_queues_only_on_scope_change(self):
        config = Config()
        config.config_path = self.config_path
        config.queue_name = "owner"
        config.additional_queues = ["audio-editing"]
        config.save(additional_queues=["audio-editing"], statuses=["Running"])
        self.assertEqual(config.additional_queues, ["audio-editing"])
        config.save(queue_name="owner")
        self.assertEqual(config.additional_queues, ["audio-editing"])
        config.save(queue_name="other")
        self.assertEqual(config.additional_queues, [])
        self.assertEqual(toml.load(config.config_path)["additional_queues"], [])

    def test_queue_discovery_includes_owners_without_jobs(self):
        monitor = JobMonitor.__new__(JobMonitor)
        monitor.known_queues = []
        monitor.hidden_queues = set()
        monitor.update_known_queues([{"queue_name": "owner"}])
        self.assertEqual(monitor.visible_queues(), ["owner", "audio-editing"])

    def test_resource_view_receives_owners_even_before_job_discovery(self):
        monitor = JobMonitor.__new__(JobMonitor)
        monitor.known_queues = []
        monitor.hidden_queues = set()
        monitor.all_jobs_data = []
        monitor.allocation_name = "allocation"
        monitor.stdscr = Mock()
        monitor.draw_main_screen = Mock()
        with patch("mtop.curses_app.show_resource_screen") as show:
            monitor.open_resource_view("nodes")
        self.assertEqual(show.call_args.args[3], {"owner", "audio-editing"})

    def test_telegram_structured_scope_includes_all_owners(self):
        with (
            patch.object(service, "_alloc_name", return_value="allocation"),
            patch.object(service, "list_allocations", return_value=[]),
            patch.object(service, "list_queues", return_value=["owner", "audio-editing"]),
            patch.object(service, "_wait", return_value={"gpu": {"current": 16, "all": 16}}),
            patch.object(service, "_queue_occ", return_value=None),
        ):
            for result in (service.scope_data(), service.gpus_data()):
                self.assertEqual(result["queue_name"], "owner")
                self.assertEqual(result["queue_names"], ["owner", "audio-editing"])

    def test_additional_owner_scope_and_totals(self):
        cfg.additional_queues = ["audio-editing", "owner", "audio-editing"]
        self.assertEqual(nodes.owner_queue_names(), ["owner", "audio-editing"])
        self.assertEqual(
            nodes.occupancy_queue_names("owner"),
            {"owner", "audio-editing", "default", "shared"},
        )
        self.assertNotIn("audio-editing", nodes.occupancy_queue_names("other"))
        snapshot = {
            "nodes": [
                {
                    "queue": name, "physical_used": 8, "allocated": 8,
                    "total": 8, "reclaimable": shared, "workloads": workloads,
                }
                for name, shared, workloads in [
                    ("owner", 0, []),
                    ("audio-editing", 4, [
                        {"kind": "Job", "queue": "shared", "gpu": 4},
                        {"kind": "Jupyter", "queue": "default", "gpu": 4},
                    ]),
                    ("other", 0, []),
                ]
            ],
            "jupyter": [],
        }
        occ = nodes.configured_occupancy(snapshot)
        self.assertEqual((occ["nodes"], occ["used"], occ["total"]), (2, 16, 16))
        refined = nodes.refine_occupancy(occ, [
            {"queue_name": "owner", "status": "Running", "gpu_count": 8},
            {"queue_name": "shared", "status": "Running", "gpu_count": 100},
            {"queue_name": "other", "status": "Running", "gpu_count": 8},
        ])
        self.assertEqual(refined["jobs_used"], 8)
        self.assertEqual(refined["jupyter_used"], 4)
        self.assertEqual(refined["reclaimable"], 4)
        self.assertEqual(refined["unknown"], 0)
        self.assertEqual(refined["used"], 16)
        self.assertEqual(occ["jobs_used"], 0)

    def test_workloads_crossing_owner_queues_are_counted_once(self):
        notebook = {
            "kind": "Jupyter", "id": "lab", "task": "lab", "gpu": 4,
            "queue": "owner", "node": "audio-node", "status": "Running",
        }
        snapshot = {
            "nodes": [
                {
                    "node": "owner-node", "queue": "owner", "total": 8,
                    "physical_used": 8, "allocated": 8, "reclaimable": 4,
                    "workloads": [
                        {"kind": "Job", "queue": "owner", "gpu": 4},
                        {"kind": "Job", "queue": "shared", "gpu": 4},
                    ],
                },
                {
                    "node": "audio-node", "queue": "audio-editing", "total": 8,
                    "physical_used": 8, "allocated": 8, "reclaimable": 0,
                    "workloads": [notebook, {"kind": "Job", "queue": "owner", "gpu": 4}],
                },
            ],
            "jupyter": [notebook],
        }
        single = nodes.occupancy_from_rows(snapshot["nodes"][:1], "owner", snapshot)
        self.assertEqual(single["jupyter_used"], 0)
        occ = nodes.refine_occupancy(nodes.configured_occupancy(snapshot), [
            {"queue_name": "owner", "status": "Running", "gpu_count": 8},
        ])
        self.assertEqual((occ["jobs_used"], occ["jupyter_used"], occ["reclaimable"]), (8, 4, 4))
        self.assertEqual(occ["used"], 16)
        self.assertEqual(occ["used"], sum(occ[key] for key in ("jobs_used", "jupyter_used", "reclaimable")))

    @patch("mtop.cloud.nodes.list_workspace_notebooks", return_value=[])
    @patch("mtop.cloud.nodes.get_queue_pods")
    @patch("mtop.cloud.nodes.list_queues")
    @patch("mtop.cloud.nodes._fetch_monitoring_inventory", return_value=[])
    @patch("mtop.cloud.nodes.get_allocation_nodes")
    def test_additional_owner_monitoring_gap_recovery(
        self, capacity, monitoring, queues, pods, notebooks,
    ):
        capacity.return_value = {"nodes": [{
            "name": "audio-node", "queue": {"id": "audio-id", "name": "audio-editing"},
            "resource_usage": {"total": {"gpu": 8}, "allocated": {"gpu": 8}},
        }]}
        queues.return_value = [
            {"id": "owner-id", "name": "owner"},
            {"id": "audio-id", "name": "audio-editing"},
            {"id": "other-id", "name": "other"},
        ]
        pods.side_effect = lambda queue_id: [{
            "name": "audio-job-worker-0", "job_name": "audio-job",
            "node_name": "audio-node", "queue_name": "audio-editing",
            "limits": {"gpu": 8}, "status": "Running", "user_email": "owner@example.org",
        }] if queue_id == "audio-id" else []
        snap = nodes.get_cluster_snapshot(
            "allocation", force=True, queue_names=nodes.occupancy_queue_names()
        )
        row = snap["nodes"][0]
        self.assertEqual(row["external_gpu"], 0)
        self.assertEqual(row["physical_used"], 8)
        self.assertEqual(row["workloads"][0]["task"], "audio-job")
        self.assertEqual(snap["inventory_source"], "monitoring+pods")
        self.assertEqual({call.args[0] for call in pods.call_args_list}, {"owner-id", "audio-id"})

    @patch("mtop.cloud.jobs.get_job_nodes", return_value=["audio-node"])
    def test_additional_owner_job_fallback(self, get_job_nodes):
        snapshot = {"nodes": [{
            "node": "audio-node", "queue": "audio-editing",
            "physical_used": 8, "total": 8, "workloads": [],
        }]}
        filled = nodes.attach_jobs_to_snapshot(snapshot, [{
            "job_name": "audio-job", "queue_name": "audio-editing",
            "status": "Running", "gpu_count": 8,
        }])
        get_job_nodes.assert_called_once_with("audio-job")
        self.assertEqual(filled["nodes"][0]["workloads"][0]["task"], "audio-job")

    def test_telegram_nodes_and_jupyters_include_additional_owner(self):
        rows = [{
            "node": name, "queue": name, "physical_used": 4, "total": 8,
            "physical_free": 4, "effective_free": 4, "reclaimable": 0,
            "workloads": [],
        } for name in ("owner", "audio-editing", "other")]
        snapshot = {"nodes": rows, "jupyter": [{
            "task": "audio-lab", "queue": "audio-editing", "node": "audio-editing",
            "node_queue": "audio-editing", "gpu": 4, "status": "Running",
        }]}
        with (
            patch.object(service, "_alloc_name", return_value="allocation"),
            patch.object(service, "_with_job_owners", side_effect=lambda rows: rows),
            patch.object(service.nodes, "get_cluster_snapshot", return_value=snapshot),
        ):
            data = service.nodes_data()
            text = service.nodes_text()
            notebooks = service.jupyter_rows()
        self.assertEqual([row["queue"] for row in data["nodes"]], ["owner", "audio-editing"])
        self.assertIn("audio-editing", text)
        self.assertNotIn("other", text)
        self.assertEqual([row["task"] for row in notebooks], ["audio-lab"])


if __name__ == "__main__":
    unittest.main()
