import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mtop.cloud import nodes
from mtop.config import config as cfg
from mtop.curses_app import JobMonitor
from mtop.tg import service
from mtop.ui import resource_screen


class OwnerDiscoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for name, value in (
            ("config_path", Path(directory.name) / "config.toml"),
            ("workspace_id", "our-workspace"),
            ("allocation_id", "our-allocation"),
            ("queue_name", "owner"),
            ("additional_queues", []),
            ("shared_queue", "shared"),
            ("default_queue", "default"),
        ):
            self.patch(cfg, name, value)
        nodes.reset_cluster_cache()
        self.addCleanup(nodes.reset_cluster_cache)
        nodes.reset_cached(nodes._cached_queue_occupancy)
        self.addCleanup(nodes.reset_cached, nodes._cached_queue_occupancy)
        self.capacity = [{
            "name": name, "queue": {"id": queue, "name": queue},
            "resource_usage": {"total": {"gpu": 8}, "allocated": {"gpu": 8}},
        } for name, queue in (
            ("owner-node", "owner"), ("audio-node", "audio-editing"),
            ("foreign-node", "other-team"),
        )]
        self.notebook = {
            "uid": "lab-id", "name": "audio-lab", "queue_name": "audio-editing",
            "allocation_id": cfg.allocation_id, "status": "Running",
            "instanceType": "4gpu", "description": "research",
        }
        monitoring = [dict(nodes._workload({
            "name": name, "job_name": name, "node_name": node, "limits": {"gpu": 8},
            "status": "Running",
        }, "Job", queue), workspace_id=workspace)
            for name, node, queue, workspace in (
                ("owner-job", "owner-node", "owner", cfg.workspace_id),
                ("foreign-job", "foreign-node", "other-team", "foreign-workspace"),
            )]
        self.mock_capacity = self.patch(nodes, "get_allocation_nodes", return_value={"nodes": self.capacity})
        self.mock_notebooks = self.patch(nodes, "list_workspace_notebooks", return_value=[self.notebook])
        self.mock_monitoring = self.patch(nodes, "_fetch_monitoring_inventory", return_value=monitoring)
        self.patch(nodes, "list_queues", return_value=[
            {"id": name, "name": name}
            for name in ("owner", "audio-editing", "shared", "default", "other-team")
        ])
        self.mock_pods = self.patch(nodes, "get_queue_pods", side_effect=lambda queue: {
            "audio-editing": [{
                "id": "lab-id", "name": "audio-lab-0", "node_name": "audio-node",
                "queue_name": "audio-editing", "limits": {"gpu": 4}, "status": "Running",
            }],
            "shared": [{
                "name": "shared-job-0", "job_name": "shared-job", "node_name": "audio-node",
                "queue_name": "shared", "limits": {"gpu": 4}, "status": "Running",
            }],
        }.get(queue, []))

    def patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def snapshot(self):
        return nodes.get_cluster_snapshot("allocation", queue_names=nodes.occupancy_queue_names())

    def test_fresh_install_without_private_extra_queue_config(self):
        self.assertEqual(nodes.owner_queue_names(), ["owner"])
        self.assertFalse(nodes._inventory_disk_path().exists())
        snapshot = self.snapshot()
        self.assertEqual(cfg.additional_queues, [])
        self.assertEqual(nodes.owner_queue_names(), ["owner", "audio-editing"])
        occ = nodes.configured_occupancy(snapshot)
        self.assertEqual((occ["nodes"], occ["used"], occ["total"]), (2, 16, 16))
        self.assertEqual((occ["jobs_used"], occ["jupyter_used"], occ["reclaimable"]), (8, 4, 4))
        audio = next(row for row in snapshot["nodes"] if row["queue"] == "audio-editing")
        self.assertEqual(audio["external_gpu"], 0)
        called = {call.args[0] for call in self.mock_pods.call_args_list}
        self.assertIn("audio-editing", called)
        self.assertNotIn("other-team", called)

        monitor = JobMonitor.__new__(JobMonitor)
        monitor.known_queues = []
        monitor.hidden_queues = set()
        monitor.update_known_queues([])
        self.assertEqual(monitor.visible_queues(), ["owner", "audio-editing", "default", "shared"])
        with (
            patch.object(service, "_alloc_name", return_value="allocation"),
            patch.object(service, "_with_job_owners", side_effect=lambda rows: rows),
        ):
            self.assertEqual({row["queue"] for row in service.nodes_data()["nodes"]}, {"owner", "audio-editing"})
            self.assertEqual([row["task"] for row in service.jupyter_rows()], ["audio-lab"])

    def test_open_resource_screen_adopts_queues_discovered_by_its_worker(self):
        screen = Mock()
        screen.getmaxyx.return_value = (45, 200)
        screen.getch.side_effect = [ord("3"), ord("1")]

        def thread(*, target, **_kwargs):
            return Mock(start=target)

        with (
            patch.object(resource_screen.threading, "Thread", side_effect=thread),
            patch.object(resource_screen.curses, "color_pair", return_value=0),
            patch.object(resource_screen.curses, "curs_set"),
            patch.object(resource_screen, "_draw_nodes") as draw_nodes,
            patch.object(resource_screen, "_draw_jupyter") as draw_jupyter,
        ):
            self.assertEqual(nodes.owner_queue_names(), ["owner"])
            result = resource_screen.show_resource_screen(
                screen, "nodes", "allocation", allowed_queues={"owner"}
            )
        self.assertEqual(result, "jobs")
        self.assertEqual({row["queue"] for row in draw_nodes.call_args.args[1]}, {"owner", "audio-editing"})
        self.assertEqual([row["task"] for row in draw_jupyter.call_args.args[1]], ["audio-lab"])

    def test_discovery_survives_primary_switch_restart_and_empty_job_list(self):
        self.snapshot()
        cfg.save(queue_name="audio-editing")
        self.assertEqual(set(nodes.owner_queue_names()), {"owner", "audio-editing"})
        cfg.save(queue_name="owner")
        nodes.reset_cluster_cache()
        self.assertEqual(nodes.owner_queue_names(), ["owner", "audio-editing"])
        self.mock_capacity.reset_mock()
        self.mock_monitoring.reset_mock()
        self.assertEqual(nodes.configured_occupancy(self.snapshot())["total"], 16)
        self.mock_capacity.assert_not_called()
        self.mock_monitoring.assert_not_called()
        monitor = JobMonitor.__new__(JobMonitor)
        monitor.known_queues = []
        monitor.hidden_queues = {"shared"}
        monitor.update_known_queues([])
        self.assertIn("audio-editing", monitor.visible_queues())
        self.assertIn("shared", monitor.known_queues)
        self.assertNotIn("shared", monitor.visible_queues())

    def test_new_owner_invalidates_a_fresh_narrow_snapshot(self):
        self.mock_notebooks.return_value = []
        first = self.snapshot()
        self.assertEqual(nodes.configured_occupancy(first)["total"], 8)
        self.mock_notebooks.return_value = [self.notebook]
        nodes.remember_owner_queues([self.notebook], workspace_scoped=True)
        second = self.snapshot()
        self.assertEqual(nodes.configured_occupancy(second)["total"], 16)
        self.assertEqual(self.mock_monitoring.call_count, 2)

    def test_occupancy_cache_changes_with_discovered_owner_set(self):
        def wait_for_occupancy():
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                result = nodes.get_queue_occupancy()
                if result is not None:
                    return result
                time.sleep(0.001)
            self.fail("occupancy worker did not finish")

        self.mock_notebooks.return_value = []
        self.assertEqual(wait_for_occupancy()["total"], 8)
        self.mock_notebooks.return_value = [self.notebook]
        nodes.remember_owner_queues([self.notebook], workspace_scoped=True)
        self.assertEqual(wait_for_occupancy()["total"], 16)

    def test_legacy_snapshot_without_coverage_is_refreshed(self):
        self.snapshot()
        data = nodes._read_disk()
        data["inventory"].pop("owner_queues", None)
        data.pop("owner_queues", None)
        nodes._write_disk(data)
        nodes.reset_cluster_cache()
        self.mock_monitoring.reset_mock()
        snapshot = self.snapshot()
        self.mock_monitoring.assert_called_once()
        self.assertEqual(nodes.configured_occupancy(snapshot)["total"], 16)

    def test_discovery_does_not_adopt_foreign_or_shared_physical_queues(self):
        nodes.remember_owner_queues([
            {"workspace_id": "foreign", "queue_name": "other-team", "node": "foreign-node"},
            {"workspace_id": cfg.workspace_id, "queue_name": "shared", "node": "foreign-node"},
            {"workspace_id": cfg.workspace_id, "queue_name": "other-allocation", "allocation_id": "elsewhere"},
            {"queue_name": "unattributed", "node": "foreign-node"},
        ], self.capacity)
        self.assertEqual(nodes.owner_queue_names(), ["owner"])
        nodes.remember_owner_queues([
            {"workspace_id": cfg.workspace_id, "queue_name": "owner", "node": "audio-node"},
        ], self.capacity)
        self.assertEqual(nodes.owner_queue_names(), ["owner", "audio-editing"])

    def test_default_notebook_placement_discovers_physical_owner(self):
        nodes.remember_owner_queues([{
            "workspace_id": cfg.workspace_id, "kind": "Jupyter",
            "queue": "default", "node": "audio-node",
        }], self.capacity)
        self.assertEqual(nodes.owner_queue_names(), ["owner", "audio-editing"])

    def test_jupyter_queue_filter_includes_cross_queue_placement(self):
        rows = [{
            "task": "lab", "status": "Running", "queue": "owner",
            "node_queue": "audio-editing", "node": "audio-node",
        }]
        self.assertEqual(resource_screen._filter_jupyter(rows, "", True, "audio-editing"), rows)
        self.assertEqual(resource_screen._filter_jupyter(rows, "", True, "owner"), rows)
        self.assertEqual(resource_screen._filter_jupyter(rows, "", True, "other-team"), [])

    def test_discovered_owners_do_not_leak_across_workspace_or_allocation(self):
        self.snapshot()
        with patch.object(cfg, "workspace_id", "another-workspace"):
            self.assertEqual(nodes.owner_queue_names(), ["owner"])
        with patch.object(cfg, "allocation_id", "another-allocation"):
            self.assertEqual(nodes.owner_queue_names(), ["owner"])
        self.assertEqual(nodes.owner_queue_names(), ["owner", "audio-editing"])

    def test_partial_disk_writes_do_not_relabel_another_allocation_inventory(self):
        self.snapshot()
        original = nodes._read_disk()
        original["job_nodes"] = {"old-job": ["old-node"]}
        new_scope = (cfg.workspace_id, "new-allocation")
        writers = [
            lambda: nodes.remember_owner_queues([{"queue_name": "new-owner"}], workspace_scoped=True),
            lambda: nodes._save_job_nodes(new_scope, {"new-job": ["new-node"]}),
            lambda: nodes._save_disk_queues(new_scope, [{"id": "new", "name": "new-owner"}], time.time()),
            lambda: nodes._save_disk_capacity(new_scope, {"nodes": [{"name": "new-node"}]}),
            lambda: nodes._save_disk_inventory(new_scope, {"workloads": [{"node": "new-node"}]}),
            lambda: nodes._save_disk_cooldown(new_scope),
        ]
        with patch.object(cfg, "allocation_id", new_scope[1]):
            for index, write in enumerate(writers):
                with self.subTest(writer=index):
                    nodes._write_disk(original)
                    nodes.reset_cluster_cache()
                    write()
                    saved = nodes._read_disk()
                    self.assertEqual(saved["allocation_id"], new_scope[1])
                    self.assertNotIn("old-job", saved.get("job_nodes", {}))
                    self.assertNotIn("owner-node", str(saved))
                    self.assertNotIn("audio-editing", str(saved))
                    nodes.reset_cluster_cache()
                    nodes._load_disk_inventory(new_scope)
                    self.assertNotIn("audio-editing", nodes.owner_queue_names())

    def test_expired_discovery_cache_is_not_reused(self):
        self.snapshot()
        data = nodes._read_disk()
        data["owner_queues"]["updated_at"] = time.time() - nodes._DISK_TTL - 1
        nodes._write_disk(data)
        nodes.reset_cluster_cache()
        self.assertEqual(nodes.owner_queue_names(), ["owner"])


if __name__ == "__main__":
    unittest.main()
