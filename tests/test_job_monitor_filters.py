"""Characterization tests for JobMonitor's filter/sort pipeline.

Pin the exact behavior of the filter_by_status -> filter_by_queue ->
apply_filter -> sort_jobs -> clamp pipeline (as composed in ``run()``),
so the Phase-2 extraction of that pipeline into a single method can be
proven behavior-preserving.
"""

import unittest
from unittest import mock

import mtop.curses_app as app_mod
from helpers import make_stdscr


def _job(name, status="Running", desc="desc", queue="q1", gpus=1, created="2026-07-01"):
    return {
        "job_name": name,
        "status": status,
        "job_desc": desc,
        "queue_name": queue,
        "gpu_count": gpus,
        "created_dt": created,
        "instance_type": "1xh100",
    }


def _make_monitor():
    with mock.patch.object(app_mod, "setup_colors"), mock.patch.object(
        app_mod.curses, "newwin"
    ):
        return app_mod.JobMonitor(make_stdscr())


class PipelineFixture(unittest.TestCase):
    """A monitor instance plus the pipeline composed exactly as run() does."""

    def setUp(self):
        self.monitor = _make_monitor()

    def pipeline(self, jobs):
        m = self.monitor
        visible = m.filter_by_status(jobs, m.selected_statuses)
        visible = m.filter_by_queue(visible)
        m.jobs_data = m.sort_jobs(m.apply_filter(visible, m.search_query))
        if m.selected_job >= len(m.jobs_data):
            m.selected_job = max(0, len(m.jobs_data) - 1)
        return m.jobs_data


class ApplyFilterTest(unittest.TestCase):
    def setUp(self):
        self.monitor = _make_monitor()

    def test_empty_query_returns_all(self):
        jobs = [_job("a"), _job("b")]
        self.assertEqual(self.monitor.apply_filter(jobs, ""), jobs)

    def test_matches_name_desc_status_instance_queue(self):
        jobs = [
            _job("alpha-train", desc="baseline"),
            _job("beta", desc="alpha experiment", queue="q2"),
            _job("gamma", status="Failed"),
            _job("delta", queue="alphaq"),
        ]
        self.assertEqual(
            [j["job_name"] for j in self.monitor.apply_filter(jobs, "alpha")],
            ["alpha-train", "beta", "delta"],
        )
        self.assertEqual(
            [j["job_name"] for j in self.monitor.apply_filter(jobs, "failed")],
            ["gamma"],
        )
        self.assertEqual(
            [j["job_name"] for j in self.monitor.apply_filter(jobs, "H100")],
            ["alpha-train", "beta", "gamma", "delta"],
        )

    def test_display_status_takes_precedence_over_status(self):
        job = _job("a", status="Pending")
        job["display_status"] = "Starting"
        self.assertEqual(self.monitor.apply_filter([job], "starting"), [job])
        self.assertEqual(self.monitor.apply_filter([job], "pending"), [])


class FilterByStatusTest(unittest.TestCase):
    def setUp(self):
        self.monitor = _make_monitor()

    def test_all_statuses_selected_returns_all(self):
        jobs = [_job("a", status="Failed")]
        self.assertEqual(
            self.monitor.filter_by_status(jobs, set(self.monitor.status_options)),
            jobs,
        )

    def test_subset_filters(self):
        jobs = [_job("a"), _job("b", status="Failed")]
        result = self.monitor.filter_by_status(jobs, {"Running"})
        self.assertEqual([j["job_name"] for j in result], ["a"])

    def test_display_status_is_used_when_present(self):
        job = _job("a", status="Pending")
        job["display_status"] = "Starting"
        self.assertEqual(self.monitor.filter_by_status([job], {"Pending"}), [])
        self.assertEqual(self.monitor.filter_by_status([job], {"Starting"}), [job])

    def test_inqueue_matches_pending_jobs_marked_in_queue(self):
        queued = _job("a", status="Pending")
        queued["in_queue"] = True
        waiting = _job("b", status="Pending")
        running = _job("c", status="Running")
        running["in_queue"] = True
        result = self.monitor.filter_by_status(
            [queued, waiting, running], {"InQueue"}
        )
        self.assertEqual([j["job_name"] for j in result], ["a"])


class FilterByQueueTest(unittest.TestCase):
    def setUp(self):
        self.monitor = _make_monitor()

    def test_no_hidden_queues_returns_all(self):
        jobs = [_job("a", queue="q1"), _job("b", queue="q2")]
        self.monitor.hidden_queues = set()
        self.assertEqual(self.monitor.filter_by_queue(jobs), jobs)

    def test_hidden_queues_are_removed(self):
        jobs = [_job("a", queue="q1"), _job("b", queue="q2")]
        self.monitor.hidden_queues = {"q2"}
        result = self.monitor.filter_by_queue(jobs)
        self.assertEqual([j["job_name"] for j in result], ["a"])


class SortJobsTest(unittest.TestCase):
    def setUp(self):
        self.monitor = _make_monitor()

    def test_sort_by_name_ascending(self):
        self.monitor.sort_column = "Job Name"
        self.monitor.sort_descending = False
        jobs = [_job("b"), _job("a"), _job("c")]
        result = self.monitor.sort_jobs(jobs)
        self.assertEqual([j["job_name"] for j in result], ["a", "b", "c"])

    def test_sort_by_gpus_descending_with_name_tiebreak(self):
        self.monitor.sort_column = "GPUs"
        self.monitor.sort_descending = True
        jobs = [_job("b", gpus=4), _job("a", gpus=4), _job("c", gpus=8)]
        result = self.monitor.sort_jobs(jobs)
        # Name tiebreak is reversed along with the primary key.
        self.assertEqual([j["job_name"] for j in result], ["c", "b", "a"])

    def test_unknown_column_falls_back_to_created(self):
        self.monitor.sort_column = "Nope"
        self.monitor.sort_descending = False
        jobs = [_job("a", created="2026-07-02"), _job("b", created="2026-07-01")]
        result = self.monitor.sort_jobs(jobs)
        self.assertEqual([j["job_name"] for j in result], ["b", "a"])


class ComposedPipelineTest(PipelineFixture):
    def test_full_pipeline_order_and_clamp(self):
        m = self.monitor
        jobs = [
            _job("keep-1", queue="q1", created="2026-07-01"),
            _job("hidden-queue", queue="q2", created="2026-07-03"),
            _job("hidden-status", status="Failed", created="2026-07-04"),
            _job("hidden-search", desc="nomatch", created="2026-07-02"),
            _job("keep-2", queue="q1", created="2026-07-05"),
        ]
        m.selected_statuses = {"Running"}
        m.hidden_queues = {"q2"}
        m.search_query = "keep"
        m.sort_column = "Created"
        m.sort_descending = False
        m.selected_job = 10

        result = self.pipeline(jobs)

        self.assertEqual([j["job_name"] for j in result], ["keep-1", "keep-2"])
        # Selection was clamped into the shrunken list.
        self.assertEqual(m.selected_job, 1)

    def test_empty_result_clamps_selection_to_zero(self):
        m = self.monitor
        m.selected_statuses = {"Failed"}
        m.selected_job = 5
        self.assertEqual(self.pipeline([_job("a")]), [])
        self.assertEqual(m.selected_job, 0)


if __name__ == "__main__":
    unittest.main()
