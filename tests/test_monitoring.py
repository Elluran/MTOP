import unittest
from unittest import mock

from helpers import SyncThread

import mtop.cloud.monitoring as monitoring


def _running_job(name="job-1"):
    return {
        "job_name": name,
        "status": "Running",
        "created_dt": "2026-07-20T00:00:00+00:00",
    }


class MonitoringRefreshTest(unittest.TestCase):
    """Cache/refresh coordination around the background util refresh."""

    def setUp(self):
        monitoring.reset_monitoring_cache()
        self.addCleanup(monitoring.reset_monitoring_cache)
        thread = mock.patch.object(monitoring.threading, "Thread", SyncThread)
        thread.start()
        self.addCleanup(thread.stop)

    def _series(self, job_name, value=50.0):
        # Timestamp must fall inside the job's computed utilization window
        # ([now-1h, now] for a running job); derive it from the window itself
        # so it can't race past the window end.
        window = monitoring.job_gpu_util_window(_running_job(job_name))
        return [
            {
                "metric": {"product_instance_name": job_name},
                "values": [value],
                "timestamps": [window[1] - 1],
            }
        ]

    def test_successful_refresh_merges_and_stamps(self):
        job = _running_job()
        with mock.patch.object(
            monitoring,
            "fetch_export_metrics_series",
            side_effect=lambda *a, **kw: self._series("job-1"),
        ):
            result = monitoring.get_job_gpu_utilization([job])
        self.assertIn("job-1", result)
        with monitoring._lock:
            self.assertGreater(monitoring._running_updated_at, 0)

    def test_fresh_cache_skips_refresh(self):
        job = _running_job()
        with monitoring._lock:
            monitoring._running_cache["job-1"] = 42.0
            monitoring._running_updated_at = monitoring.time.time()
        with mock.patch.object(
            monitoring, "fetch_export_metrics_series"
        ) as fetch:
            result = monitoring.get_job_gpu_utilization([job])
        fetch.assert_not_called()
        self.assertEqual(result, {"job-1": 42.0})

    def test_historical_jobs_served_from_historical_cache(self):
        job = {"job_name": "old-1", "status": "Completed"}
        with monitoring._lock:
            monitoring._historical_cache["old-1"] = 7.5
        result = monitoring.get_job_gpu_utilization([job])
        self.assertEqual(result, {"old-1": 7.5})

    def test_fetch_running_util_ignores_non_running_jobs(self):
        jobs = [
            _running_job("run-1"),
            {"job_name": "done-1", "status": "Completed"},
        ]
        with mock.patch.object(
            monitoring,
            "fetch_export_metrics_series",
            side_effect=lambda *a, **kw: self._series("run-1"),
        ) as fetch:
            result = monitoring._fetch_running_util(jobs)
        self.assertEqual(set(result), {"run-1"})
        self.assertEqual(fetch.call_count, 1)

    def test_failed_running_fetch_is_retried_after_short_delay(self):
        """A failed fetch must not suppress retries for the whole interval."""
        job = _running_job()
        with mock.patch.object(
            monitoring, "fetch_export_metrics_series", return_value=None
        ) as fetch:
            self.assertEqual(monitoring.get_job_gpu_utilization([job]), {})
            self.assertEqual(fetch.call_count, 1)
            # Aging the timestamp by just the failure delay (not the full
            # REFRESH_INTERVAL_SECONDS) already allows a retry.
            with monitoring._lock:
                monitoring._running_updated_at -= (
                    monitoring.FAILED_RETRY_DELAY_SECONDS
                )
            monitoring.get_job_gpu_utilization([job])
            self.assertEqual(fetch.call_count, 2)

    def test_failed_group_fetch_returns_none(self):
        job = _running_job()
        with mock.patch.object(
            monitoring, "fetch_export_metrics_series", return_value=None
        ):
            self.assertIsNone(monitoring._fetch_running_util([job]))


if __name__ == "__main__":
    unittest.main()
