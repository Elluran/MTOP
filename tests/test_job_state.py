"""Tests for JobState: what one refresh round collects, and how it fails.

The cloud layer is stubbed at the mtop.job_state module boundary (the same
seam tests/itest/driver.py patches), so nothing touches the network.
"""

import unittest
from unittest import mock

from helpers import SyncThread

from mtop import job_state
from mtop.job_state import JobState


def _job(name, queue="q1", status="Running"):
    return {"job_name": name, "queue_name": queue, "status": status}


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.jobs = [_job("a", queue="q1"), _job("b", queue="q2")]
        self.patches = [
            mock.patch.object(job_state, "list_jobs", lambda **kw: {"jobs": self.jobs}),
            mock.patch.object(
                job_state, "jobs_from_list_response", lambda resp: (resp["jobs"], None)
            ),
            mock.patch.object(job_state, "get_job_gpu_utilization", lambda jobs: {}),
            mock.patch.object(job_state, "is_gpu_util_loading", lambda: False),
            mock.patch.object(job_state, "enrich_job_priorities", lambda jobs: None),
            mock.patch.object(job_state, "apply_display_status", lambda jobs: None),
            mock.patch.object(
                job_state.allocations, "list_allocations", lambda: [], create=True
            ),
            mock.patch.object(
                job_state.allocations, "get_allocation_status", lambda: None
            ),
            mock.patch.object(job_state.nodes, "get_queue_occupancy", lambda: None),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.state = JobState()

    def test_jobs_and_queues_are_collected(self):
        self.state.refresh()
        self.assertEqual(
            [j["job_name"] for j in self.state.all_jobs_data], ["a", "b"]
        )
        self.assertEqual(self.state.known_queues, ["q1", "q2"])
        self.assertIsNone(self.state.jobs_error)

    def test_gpu_util_marks_running_jobs_pending_while_loading(self):
        with mock.patch.object(job_state, "is_gpu_util_loading", lambda: True):
            self.state.refresh()
        self.assertTrue(all(j["gpu_util_pending"] for j in self.state.all_jobs_data))
        self.assertTrue(all(j["gpu_util"] is None for j in self.state.all_jobs_data))

    def test_gpu_util_values_are_applied(self):
        with mock.patch.object(
            job_state, "get_job_gpu_utilization", lambda jobs: {"a": 42.0}
        ):
            self.state.refresh()
        by_name = {j["job_name"]: j for j in self.state.all_jobs_data}
        self.assertEqual(by_name["a"]["gpu_util"], 42.0)
        self.assertFalse(by_name["a"]["gpu_util_pending"])
        self.assertIsNone(by_name["b"]["gpu_util"])

    def test_fetch_error_is_recorded_and_last_good_data_kept(self):
        self.state.refresh()

        def boom(**kw):
            raise RuntimeError("api down")

        with mock.patch.object(job_state, "list_jobs", boom):
            self.state.refresh()
        self.assertEqual(self.state.jobs_error, "api down")
        self.assertEqual(len(self.state.all_jobs_data), 2)

    def test_response_error_is_recorded(self):
        with mock.patch.object(
            job_state, "jobs_from_list_response", lambda resp: ([], "bad response")
        ):
            self.state.refresh()
        self.assertEqual(self.state.jobs_error, "bad response")
        self.assertEqual(self.state.all_jobs_data, [])

    def test_monitoring_failure_does_not_break_the_round(self):
        def boom(jobs):
            raise RuntimeError("monitoring down")

        with mock.patch.object(job_state, "get_job_gpu_utilization", boom):
            self.state.refresh()
        self.assertEqual(len(self.state.all_jobs_data), 2)
        self.assertIsNone(self.state.jobs_error)

    def test_allocation_gpu_totals_are_parsed(self):
        status = {"gpu": {"all": "16", "current": "4"}}
        with mock.patch.object(
            job_state.allocations, "get_allocation_status", lambda: status
        ):
            self.state.refresh()
        self.assertEqual((self.state.gpu_used, self.state.gpu_total), (4, 16))

    def test_allocation_name_resolved_once_from_the_allocations_list(self):
        allocs = [{"id": job_state.cfg.allocation_id, "name": "test-alloc"}]
        with mock.patch.object(
            job_state.allocations, "list_allocations", lambda: allocs
        ):
            self.state.refresh()
        self.assertEqual(self.state.allocation_name, "test-alloc")

    def test_queue_occupancy_keeps_last_value_when_unavailable(self):
        with mock.patch.object(
            job_state.nodes, "get_queue_occupancy", lambda: {"used": 8, "total": 16}
        ):
            self.state.refresh()
        self.state.refresh()  # stub returns None again
        self.assertEqual(self.state.queue_occupancy, {"used": 8, "total": 16})


class JobNodesTest(unittest.TestCase):
    def setUp(self):
        self.state = JobState()

    def test_fetch_populates_the_cache(self):
        with mock.patch.object(
            job_state, "get_job_nodes", lambda *a: ["node-1"]
        ), mock.patch.object(job_state.threading, "Thread", SyncThread):
            self.state.schedule_job_nodes_fetch("a")
        state = self.state.nodes_state("a")
        self.assertEqual(state["nodes"], ["node-1"])
        self.assertFalse(state["loading"])
        self.assertIsNone(state["error"])

    def test_fetch_error_is_stored_per_job(self):
        def boom(*a):
            raise RuntimeError("no nodes")

        with mock.patch.object(
            job_state, "get_job_nodes", boom
        ), mock.patch.object(job_state.threading, "Thread", SyncThread):
            self.state.schedule_job_nodes_fetch("a")
        self.assertEqual(self.state.nodes_state("a")["error"], "no nodes")

    def test_fresh_cache_entry_is_not_refetched(self):
        calls = []

        def counting(*a):
            calls.append(a)
            return ["node-1"]

        with mock.patch.object(
            job_state, "get_job_nodes", counting
        ), mock.patch.object(job_state.threading, "Thread", SyncThread):
            self.state.schedule_job_nodes_fetch("a")
            self.state.schedule_job_nodes_fetch("a")
        self.assertEqual(len(calls), 1)

    def test_unknown_job_has_an_empty_state(self):
        self.assertEqual(self.state.nodes_state("nope"), {})
        self.assertEqual(self.state.nodes_states(["nope"]), {"nope": {}})


if __name__ == "__main__":
    unittest.main()
