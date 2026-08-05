"""Characterization tests for the Jobs-view filter/sort pipeline.

Pin the exact behavior of the filter_by_status -> filter_by_queue ->
apply_search -> sort_jobs -> clamp pipeline: the pure helpers in
``mtop.job_filters`` directly, and their composition in
``JobMonitor._visible_jobs``.
"""

import unittest
from unittest import mock

from helpers import make_stdscr

import mtop.curses_app as app_mod
from mtop import job_filters as jf

STATUS_OPTIONS = ["Running", "Pending", "InQueue", "Failed"]


def _job(
    name, status="Running", desc="desc", queue="q1", gpus=1,
    created="2026-07-01", try_count=None,
):
    return {
        "job_name": name,
        "status": status,
        "job_desc": desc,
        "queue_name": queue,
        "gpu_count": gpus,
        "created_dt": created,
        "instance_type": "1xh100",
        "try_count": try_count,
    }


class ApplySearchTest(unittest.TestCase):
    def test_empty_query_returns_all(self):
        jobs = [_job("a"), _job("b")]
        self.assertEqual(jf.apply_search(jobs, ""), jobs)

    def test_matches_name_desc_status_instance_queue(self):
        jobs = [
            _job("alpha-train", desc="baseline"),
            _job("beta", desc="alpha experiment", queue="q2"),
            _job("gamma", status="Failed"),
            _job("delta", queue="alphaq"),
        ]
        self.assertEqual(
            [j["job_name"] for j in jf.apply_search(jobs, "alpha")],
            ["alpha-train", "beta", "delta"],
        )
        self.assertEqual(
            [j["job_name"] for j in jf.apply_search(jobs, "failed")],
            ["gamma"],
        )
        self.assertEqual(
            [j["job_name"] for j in jf.apply_search(jobs, "H100")],
            ["alpha-train", "beta", "gamma", "delta"],
        )

    def test_display_status_takes_precedence_over_status(self):
        job = _job("a", status="Pending")
        job["display_status"] = "Starting"
        self.assertEqual(jf.apply_search([job], "starting"), [job])
        self.assertEqual(jf.apply_search([job], "pending"), [])


class FilterByStatusTest(unittest.TestCase):
    def filter(self, jobs, selected):
        return jf.filter_by_status(jobs, selected, STATUS_OPTIONS)

    def test_all_statuses_selected_returns_all(self):
        jobs = [_job("a", status="Failed")]
        self.assertEqual(self.filter(jobs, set(STATUS_OPTIONS)), jobs)

    def test_subset_filters(self):
        jobs = [_job("a"), _job("b", status="Failed")]
        result = self.filter(jobs, {"Running"})
        self.assertEqual([j["job_name"] for j in result], ["a"])

    def test_display_status_is_used_when_present(self):
        job = _job("a", status="Pending")
        job["display_status"] = "Starting"
        self.assertEqual(self.filter([job], {"Pending"}), [])
        self.assertEqual(self.filter([job], {"Starting"}), [job])

    def test_inqueue_matches_pending_jobs_marked_in_queue(self):
        queued = _job("a", status="Pending")
        queued["in_queue"] = True
        waiting = _job("b", status="Pending")
        running = _job("c", status="Running")
        running["in_queue"] = True
        result = self.filter([queued, waiting, running], {"InQueue"})
        self.assertEqual([j["job_name"] for j in result], ["a"])


class FilterByQueueTest(unittest.TestCase):
    def test_no_hidden_queues_returns_all(self):
        jobs = [_job("a", queue="q1"), _job("b", queue="q2")]
        self.assertEqual(jf.filter_by_queue(jobs, set()), jobs)

    def test_hidden_queues_are_removed(self):
        jobs = [_job("a", queue="q1"), _job("b", queue="q2")]
        result = jf.filter_by_queue(jobs, {"q2"})
        self.assertEqual([j["job_name"] for j in result], ["a"])


class SortJobsTest(unittest.TestCase):
    def test_sort_by_name_ascending(self):
        jobs = [_job("b"), _job("a"), _job("c")]
        result = jf.sort_jobs(jobs, "Job Name", False)
        self.assertEqual([j["job_name"] for j in result], ["a", "b", "c"])

    def test_sort_by_gpus_descending_with_name_tiebreak(self):
        jobs = [_job("b", gpus=4), _job("a", gpus=4), _job("c", gpus=8)]
        result = jf.sort_jobs(jobs, "GPUs", True)
        # Name tiebreak is reversed along with the primary key.
        self.assertEqual([j["job_name"] for j in result], ["c", "b", "a"])

    def test_sort_by_retries_puts_unknown_counts_first(self):
        jobs = [_job("a", try_count=3), _job("b"), _job("c", try_count=10)]
        result = jf.sort_jobs(jobs, "Re", False)
        self.assertEqual([j["job_name"] for j in result], ["b", "a", "c"])

    def test_unknown_column_falls_back_to_created(self):
        jobs = [_job("a", created="2026-07-02"), _job("b", created="2026-07-01")]
        result = jf.sort_jobs(jobs, "Nope", False)
        self.assertEqual([j["job_name"] for j in result], ["b", "a"])

    def test_no_sort_keeps_the_incoming_order(self):
        jobs = [_job("b"), _job("a")]
        result = jf.sort_jobs(jobs, jf.NO_SORT, True)
        self.assertEqual([j["job_name"] for j in result], ["b", "a"])
        self.assertIsNot(result, jobs)


class ResolveSortTest(unittest.TestCase):
    def test_known_column_and_direction_kept(self):
        self.assertEqual(jf.resolve_sort("GPUs", False), ("GPUs", False))

    def test_unknown_column_and_missing_direction_default(self):
        self.assertEqual(
            jf.resolve_sort("Nope", None),
            (jf.DEFAULT_SORT_COLUMN, jf.DEFAULT_SORT_DESCENDING),
        )

    def test_persisted_no_sort_survives(self):
        self.assertEqual(jf.resolve_sort(jf.NO_SORT, False), (jf.NO_SORT, False))


class CycleSortTest(unittest.TestCase):
    def test_click_cycles_ascending_descending_off(self):
        state = jf.cycle_sort("Created", True, "GPUs")
        self.assertEqual(state, ("GPUs", False))
        state = jf.cycle_sort(*state, "GPUs")
        self.assertEqual(state, ("GPUs", True))
        column, _ = jf.cycle_sort(*state, "GPUs")
        self.assertEqual(column, jf.NO_SORT)

    def test_click_on_another_column_restarts_the_cycle(self):
        self.assertEqual(jf.cycle_sort(jf.NO_SORT, True, "Status"), ("Status", False))
        self.assertEqual(jf.cycle_sort("GPUs", True, "Status"), ("Status", False))


class SelectedStatusesTest(unittest.TestCase):
    def test_empty_or_unknown_saved_selection_defaults_to_all(self):
        self.assertEqual(
            jf.resolve_selected_statuses(None, STATUS_OPTIONS), set(STATUS_OPTIONS)
        )
        self.assertEqual(
            jf.resolve_selected_statuses(["Bogus"], STATUS_OPTIONS),
            set(STATUS_OPTIONS),
        )

    def test_saved_selection_is_intersected_with_options(self):
        self.assertEqual(
            jf.resolve_selected_statuses(["Failed", "Bogus"], STATUS_OPTIONS),
            {"Failed"},
        )

    def test_ordered_statuses_follows_options_order(self):
        self.assertEqual(
            jf.ordered_statuses(STATUS_OPTIONS, {"Failed", "Running"}),
            ["Running", "Failed"],
        )

    def test_all_statuses_selected(self):
        self.assertTrue(jf.all_statuses_selected(STATUS_OPTIONS, set(STATUS_OPTIONS)))
        self.assertFalse(jf.all_statuses_selected(STATUS_OPTIONS, {"Running"}))


class KnownQueuesTest(unittest.TestCase):
    def test_new_queues_appended_in_discovery_order(self):
        jobs = [_job("a", queue="q2"), _job("b", queue="q3"), _job("c", queue="q2")]
        self.assertEqual(jf.known_queues_from(["q1"], jobs), ["q1", "q2", "q3"])

    def test_missing_queue_names_ignored_and_input_not_mutated(self):
        known = ["q1"]
        jobs = [{"job_name": "a"}, _job("b", queue="")]
        self.assertEqual(jf.known_queues_from(known, jobs), ["q1"])
        self.assertEqual(known, ["q1"])

    def test_visible_queues_drops_hidden(self):
        self.assertEqual(jf.visible_queues(["q1", "q2"], {"q2"}), ["q1"])


class ComposedPipelineTest(unittest.TestCase):
    """The monitor still composes the helpers in the documented order."""

    def setUp(self):
        with mock.patch.object(app_mod, "setup_colors"), mock.patch.object(
            app_mod.curses, "newwin"
        ):
            self.monitor = app_mod.JobMonitor(make_stdscr())

    def pipeline(self, jobs):
        self.monitor.state.all_jobs_data = jobs
        return self.monitor._visible_jobs()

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

    def test_header_click_cycles_the_sort_and_persists_it(self):
        m = self.monitor
        m.state.all_jobs_data = [_job("b"), _job("c"), _job("a")]
        m.sort_column, m.sort_descending = "Created", True

        def click():
            with mock.patch.object(
                m.screen, "column_header_at", return_value="Job Name"
            ), mock.patch.object(app_mod.cfg, "save") as save, mock.patch.object(
                m, "draw_main_screen"
            ):
                self.assertTrue(m.sort_by_column_at(0, 8))
            return save.call_args.kwargs

        self.assertEqual(click()["sort_column"], "Job Name")
        self.assertEqual([j["job_name"] for j in m.jobs_data], ["a", "b", "c"])
        self.assertEqual(click()["sort_descending"], True)
        self.assertEqual([j["job_name"] for j in m.jobs_data], ["c", "b", "a"])
        # Third click drops sorting: the API order comes back.
        self.assertEqual(click()["sort_column"], jf.NO_SORT)
        self.assertEqual([j["job_name"] for j in m.jobs_data], ["b", "c", "a"])

    def test_click_outside_the_header_row_is_not_a_sort(self):
        m = self.monitor
        with mock.patch.object(m.screen, "column_header_at", return_value=None):
            self.assertFalse(m.sort_by_column_at(0, 20))

    def test_empty_result_clamps_selection_to_zero(self):
        m = self.monitor
        m.selected_statuses = {"Failed"}
        m.selected_job = 5
        self.assertEqual(self.pipeline([_job("a")]), [])
        self.assertEqual(m.selected_job, 0)


if __name__ == "__main__":
    unittest.main()
