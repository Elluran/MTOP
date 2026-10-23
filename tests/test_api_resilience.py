import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from mtop.cloud import http, jobs, jobs_cache
from mtop.curses_app import JobMonitor
from mtop.utils import reset_cached


class ReadRetryTest(unittest.TestCase):
    @patch.object(http.time, "sleep")
    @patch.object(http.requests, "get")
    def test_connection_reset_then_success(self, get, sleep):
        success = Mock(status_code=200)
        get.side_effect = [requests.ConnectionError("Connection reset by peer"), success]
        self.assertIs(http.get("https://example.test", timeout=30), success)
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(0.25)

    @patch.object(http.time, "sleep")
    @patch.object(http.requests, "get")
    def test_retry_is_bounded_for_connection_timeout_and_body_errors(self, get, sleep):
        for kind in (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            with self.subTest(kind=kind):
                get.reset_mock()
                get.side_effect = kind("disconnected")
                with self.assertRaises(kind):
                    http.get("https://example.test", timeout=30)
                self.assertEqual(get.call_count, 3)

    @patch.object(http.time, "sleep")
    @patch.object(http.requests, "get")
    def test_retry_gateway_errors_but_not_auth_or_rate_limits(self, get, sleep):
        for status in (200, 401, 403, 404, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                get.reset_mock()
                response = Mock(status_code=status)
                get.return_value = response
                self.assertIs(http.get("https://example.test"), response)
                self.assertEqual(get.call_count, 3 if status >= 500 else 1)

    @patch.object(http.requests, "get", side_effect=requests.exceptions.SSLError("certificate"))
    def test_certificate_errors_are_not_retried(self, get):
        with self.assertRaises(requests.exceptions.SSLError):
            http.get("https://example.test")
        get.assert_called_once()


class JobsOutageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "jobs.json"
        patcher = patch.object(jobs_cache, "_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        reset_cached(jobs.list_jobs)
        self.addCleanup(reset_cached, jobs.list_jobs)
        self.query = dict(api_key="secret-not-for-disk", workspace_id="our-workspace", region="SR008",
                          allocation_name="allocation", status=["Running", "Pending"])
        self.rows = [{"job_name": "job-1", "status": "Running", "queue_name": "audio-editing"}]
        self.error = {"error_message": "Connection reset by peer", "status_code": None}

    def fetch(self, **overrides):
        # Simulate a process restart (only the disk cache survives).
        reset_cached(jobs.list_jobs)
        return jobs.list_jobs(**dict(self.query, **overrides))

    def seed(self, rows=None):
        with patch.object(jobs, "_fetch_jobs", return_value={"jobs": self.rows if rows is None else rows}):
            return self.fetch()

    def test_restart_during_outage_keeps_rows_and_error(self):
        success = self.seed()
        with patch.object(jobs, "_fetch_jobs", return_value=self.error):
            stale = self.fetch()
        self.assertEqual(jobs.jobs_from_list_response(stale), (self.rows, self.error["error_message"]))
        self.assertTrue(stale["cached"])
        self.assertEqual(stale["jobs_updated_at"], success["jobs_updated_at"])
        self.assertNotIn("secret-not-for-disk", self.path.read_text())

    def test_outage_does_not_cross_query_scope(self):
        self.seed()
        with patch.object(jobs, "_fetch_jobs", return_value=self.error):
            for changes in ({"workspace_id": "foreign"}, {"allocation_name": "another"},
                            {"region": "SR006"}, {"status": ["Completed"]}, {"offset": 1}):
                with self.subTest(changes=changes):
                    self.assertNotIn("jobs", self.fetch(**changes))
            with patch.object(jobs_cache.cfg, "allocation_id", "another-id"):
                self.assertNotIn("jobs", self.fetch())

    def test_expired_or_corrupt_cache_is_not_used(self):
        self.seed()
        with (
            patch.object(jobs, "_fetch_jobs", return_value=self.error),
            patch.object(jobs_cache.time, "time", return_value=time.time() + jobs_cache.JOBS_CACHE_TTL + 1),
        ):
            self.assertNotIn("jobs", self.fetch())
        self.path.write_text("invalid JSON")
        with patch.object(jobs, "_fetch_jobs", return_value=self.error):
            self.assertNotIn("jobs", self.fetch())

    def test_successful_empty_result_replaces_old_jobs(self):
        self.seed()
        self.seed([])
        with patch.object(jobs, "_fetch_jobs", return_value=self.error):
            self.assertEqual(self.fetch()["jobs"], [])

    def test_allocation_api_outage_can_recover_query_name_from_same_scope(self):
        self.seed()
        monitor = JobMonitor.__new__(JobMonitor)
        with (
            patch("mtop.curses_app.allocations.fetch_allocations_blocking", return_value=[]),
            patch.object(jobs_cache.cfg, "workspace_id", self.query["workspace_id"]),
            patch.object(jobs_cache.cfg, "region", self.query["region"]),
        ):
            self.assertEqual(monitor.current_allocation_name(block=True), "allocation")
            with patch.object(jobs_cache.cfg, "allocation_id", "foreign"):
                self.assertIsNone(monitor.current_allocation_name(block=True))

    def test_failed_second_page_cannot_replace_complete_cache(self):
        self.seed()
        first = Mock(status_code=200)
        first.json.return_value = {"count": 2, "jobs": [{"job_name": "partial"}]}
        with (
            patch.object(jobs, "get_token", return_value="token"),
            patch.object(http, "get", side_effect=[first, requests.ConnectionError("reset")]),
        ):
            stale = self.fetch(limit=1)
        self.assertEqual(stale["jobs"], self.rows)
        self.assertTrue(stale["cached"])

    def test_auth_failure_is_visible_and_next_success_clears_error(self):
        self.seed()
        with patch.object(jobs, "_fetch_jobs", side_effect=RuntimeError("Authentication failed")):
            self.assertIn("Authentication failed", self.fetch()["error_message"])
        recovered = self.seed()
        self.assertFalse(recovered["cached"])
        self.assertNotIn("error_message", recovered)

    def test_tui_accepts_stale_rows_and_expires_memory_cache(self):
        monitor = JobMonitor.__new__(JobMonitor)
        monitor.all_jobs_data = []
        monitor.jobs_updated_at = None
        monitor.accept_jobs_response(self.error)
        self.assertEqual(monitor.all_jobs_data, [])
        self.assertIsNone(monitor.jobs_updated_at)
        monitor.accept_jobs_response(dict(self.seed(), **self.error, cached=True))
        self.assertEqual(monitor.all_jobs_data, self.rows)
        self.assertEqual(monitor.jobs_error, self.error["error_message"])
        monitor.accept_jobs_response(self.error)
        self.assertEqual(monitor.all_jobs_data, self.rows)
        monitor.jobs_updated_at -= jobs_cache.JOBS_CACHE_TTL + 1
        monitor.accept_jobs_response(self.error)
        self.assertEqual(monitor.all_jobs_data, [])
        self.assertIsNone(monitor.jobs_updated_at)
        monitor.accept_jobs_response(self.seed())
        self.assertIsNone(monitor.jobs_error)


if __name__ == "__main__":
    unittest.main()
