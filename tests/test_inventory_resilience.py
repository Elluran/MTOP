import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from mtop.cloud import nodes


class InventoryOutageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.patch(nodes.cfg, "config_path", Path(directory.name) / "config.toml")
        self.patch(nodes.cfg, "workspace_id", "workspace")
        self.patch(nodes.cfg, "allocation_id", "allocation")
        self.patch(nodes.cfg, "queue_name", "owner")
        self.patch(nodes.cfg, "additional_queues", [])
        self.patch(nodes.cfg, "shared_queue", "shared")
        self.patch(nodes.cfg, "default_queue", "default")
        nodes.reset_cluster_cache()
        self.addCleanup(nodes.reset_cluster_cache)
        self.scope = (nodes.cfg.workspace_id, nodes.cfg.allocation_id)
        self.old = time.time() - 120
        self.capacity = [{
            "name": name, "queue": {"name": "owner"},
            "resource_usage": {"total": {"gpu": 8}, "allocated": {"gpu": 8}},
        } for name in ("node-a", "node-b")]
        self.workloads = [nodes._workload({
            "name": f"job-{label}-0", "job_name": f"job-{label}",
            "node_name": f"node-{label}", "user_email": f"{label}@team.test",
            "limits": {"gpu": 8}, "status": "Running",
        }, "Job", queue) for label, queue in (("a", "owner"), ("b", "shared"))]
        self.good = dict(updated_at=self.old, pods_updated_at=self.old, workloads=self.workloads,
                         owner_queues=["owner"], source="monitoring", incomplete=False, error=None)
        self.partial = dict(self.good, updated_at=time.time(), pods_updated_at=time.time(),
                            workloads=self.workloads[:1], incomplete=True, error="reset")
        nodes._last_good_inventory[self.scope] = copy.deepcopy(self.good)
        nodes._inventory_cache[self.scope] = copy.deepcopy(self.partial)
        nodes._capacity_cache[self.scope] = dict(updated_at=time.time(), nodes=self.capacity, error=None)
        self.patch(nodes, "get_allocation_nodes", return_value={"nodes": self.capacity})
        self.patch(nodes, "list_workspace_notebooks", return_value=[])
        self.monitoring = self.patch(nodes, "_fetch_monitoring_inventory", return_value=self.workloads[:1])
        self.queues = self.patch(nodes, "list_queues", return_value=[
            {"id": "owner", "name": "owner"}, {"id": "shared", "name": "shared"},
        ])
        self.cached_pods = self.patch(nodes, "_get_queue_pods_cached", return_value=([], None))

        def queue_inventory(queue, *_args, **_kwargs):
            if queue["name"] == "shared":
                raise requests.ConnectionError("ConnectionResetError(54)")
            return self.workloads[:1]

        self.queue_inventory = self.patch(nodes, "_fetch_queue_inventory", side_effect=queue_inventory)

    def patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def snapshot(self, force=False):
        return nodes.get_cluster_snapshot("allocation", force=force, queue_names={"owner", "shared"})

    def assert_preserved(self, snapshot):
        node_b = next(row for row in snapshot["nodes"] if row["node"] == "node-b")
        self.assertEqual([item["user"] for item in node_b["workloads"]], ["b@team.test"])
        self.assertEqual(node_b["external_gpu"], 0)
        self.assertTrue(snapshot["incomplete"])
        self.assertTrue(snapshot["error"])
        self.assertEqual(snapshot["inventory_updated_at"], self.old)

    def test_partial_memory_cache_uses_richer_good_without_refresh(self):
        self.assert_preserved(self.snapshot())
        self.monitoring.assert_not_called()

    def test_repeated_connection_reset_preserves_richer_good(self):
        self.monitoring.side_effect = requests.ConnectionError("ConnectionResetError(54)")
        self.assert_preserved(self.snapshot(force=True))
        self.assert_preserved(self.snapshot(force=True))

    def test_failed_queue_slice_keeps_original_age_on_repeat_and_disk(self):
        self.assert_preserved(self.snapshot(force=True))
        self.assert_preserved(self.snapshot(force=True))
        self.assertEqual(nodes._read_disk()["inventory"]["pods_updated_at"], self.old)

    def test_expired_good_cannot_fill_partial_cache(self):
        nodes._last_good_inventory[self.scope]["pods_updated_at"] = time.time() - nodes._DISK_TTL - 1
        snapshot = self.snapshot()
        node_b = next(row for row in snapshot["nodes"] if row["node"] == "node-b")
        self.assertEqual(node_b["workloads"], [])
        self.assertEqual(node_b["external_gpu"], 8)

    def test_stale_queue_pod_response_keeps_its_observation_time(self):
        nodes._queue_pods_cache["shared"] = (self.old, [])
        self.cached_pods.side_effect = lambda queue: ([], "reset" if queue == "shared" else None)
        self.queue_inventory.side_effect = lambda queue, *_args, **_kwargs: (
            self.workloads[1:] if queue["name"] == "shared" else self.workloads[:1]
        )
        self.assert_preserved(self.snapshot(force=True))

    def test_released_node_does_not_get_old_identity(self):
        self.capacity[1]["resource_usage"]["allocated"]["gpu"] = 0
        snapshot = self.snapshot()
        node_b = next(row for row in snapshot["nodes"] if row["node"] == "node-b")
        self.assertEqual(node_b["workloads"], [])
        self.assertEqual(node_b["physical_used"], 0)

    def test_current_identity_wins_and_old_pod_must_fit(self):
        for gpu in (4, 8):
            with self.subTest(gpu=gpu):
                new = dict(self.workloads[1], pod="new-pod", task="new-job", gpu=gpu, user="new@team.test")
                nodes._inventory_cache[self.scope] = dict(self.partial, workloads=[self.workloads[0], new])
                snapshot = self.snapshot()
                node_b = next(row for row in snapshot["nodes"] if row["node"] == "node-b")
                self.assertEqual([item["user"] for item in node_b["workloads"]], ["new@team.test"])
                self.assertEqual(node_b["physical_used"], 8)

    def test_successful_refresh_replaces_old_identity_and_clears_error(self):
        new = dict(self.workloads[1], pod="new-pod", task="new-job", user="new@team.test")
        self.monitoring.return_value = [self.workloads[0], new]
        snapshot = self.snapshot(force=True)
        self.assertIsNone(snapshot["error"])
        self.assertFalse(snapshot["incomplete"])
        self.assertGreater(snapshot["inventory_updated_at"], self.old)
        node_b = next(row for row in snapshot["nodes"] if row["node"] == "node-b")
        self.assertEqual([item["user"] for item in node_b["workloads"]], ["new@team.test"])

    def test_missing_shared_queue_keeps_last_good_and_reports_gap(self):
        self.monitoring.return_value = None
        self.queues.return_value = [{"id": "owner", "name": "owner"}]
        self.assert_preserved(self.snapshot(force=True))

    def test_missing_shared_without_cache_is_unknown_not_jupyter(self):
        nodes._last_good_inventory.clear()
        nodes._inventory_cache.clear()
        self.monitoring.return_value = None
        self.queues.return_value = [{"id": "owner", "name": "owner"}]
        snapshot = self.snapshot(force=True)
        self.assertTrue(snapshot["incomplete"])
        self.assertIn("missing workload identities", snapshot["error"])
        occ = nodes.refine_occupancy(nodes.configured_occupancy(snapshot), [])
        self.assertEqual((occ["used"], occ["jobs_used"], occ["jupyter_used"], occ["unknown"]), (16, 8, 0, 8))

    def test_legacy_falsely_complete_cache_with_missing_shared_refreshes(self):
        nodes._inventory_cache[self.scope] = dict(self.partial, incomplete=False, error=None)
        self.monitoring.return_value = self.workloads
        snapshot = self.snapshot()
        self.monitoring.assert_called_once()
        self.assertFalse(snapshot["incomplete"])
        self.assertIsNone(snapshot["error"])
        self.assertEqual(nodes.configured_occupancy(snapshot)["reclaimable"], 8)

    def test_restart_refreshes_falsely_complete_disk_inventory_immediately(self):
        legacy = dict(self.partial, source="pods", incomplete=False, error=None)
        nodes._save_disk_inventory(self.scope, legacy)
        nodes.reset_cluster_cache()
        self.monitoring.return_value = self.workloads
        snapshot = self.snapshot()
        self.monitoring.assert_called_once()
        self.assertEqual(nodes.configured_occupancy(snapshot)["reclaimable"], 8)


if __name__ == "__main__":
    unittest.main()
