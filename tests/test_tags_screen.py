import curses
import unittest
from unittest import mock
from unittest.mock import MagicMock, patch

import mtop.ui.tags_screen as tags_screen
from mtop.ui.tags_screen import (
    aggregate_tags,
    available_gpus,
    extract_tag,
    queue_gpu_totals,
    share_segments,
    show_tags_screen,
    tag_color_index,
)


def _job(name, desc, gpus, status="Running", queue="q1"):
    return {
        "job_name": name,
        "job_desc": desc,
        "gpu_count": gpus,
        "status": status,
        "queue_name": queue,
    }


class ExtractTagTest(unittest.TestCase):
    def test_extracts_hash_plus_digits(self):
        self.assertEqual(extract_tag("training run #1234"), "#1234")
        self.assertEqual(extract_tag("#42"), "#42")

    def test_extracts_id_prefixed_tag(self):
        self.assertEqual(extract_tag("training run #ID1234"), "#ID1234")
        self.assertEqual(extract_tag("#ID42"), "#ID42")

    def test_id_prefix_case_normalized(self):
        self.assertEqual(extract_tag("run #id1234"), "#ID1234")
        self.assertEqual(extract_tag("run #Id1234"), "#ID1234")

    def test_first_tag_wins(self):
        self.assertEqual(extract_tag("a #111 b #222"), "#111")
        self.assertEqual(extract_tag("a #ID111 b #222"), "#ID111")

    def test_no_tag(self):
        self.assertIsNone(extract_tag("no tag here"))
        self.assertIsNone(extract_tag("hash without digits #abc"))
        self.assertIsNone(extract_tag("id without digits #ID"))
        self.assertIsNone(extract_tag(""))
        self.assertIsNone(extract_tag(None))


class AggregateTagsTest(unittest.TestCase):
    def test_sums_gpus_per_tag(self):
        jobs = [
            _job("j1", "run #100", 8),
            _job("j2", "another #100 run", 4),
            _job("j3", "run #200", 2),
        ]
        rows, total_gpus, total_jobs = aggregate_tags(jobs)
        self.assertEqual(total_gpus, 14)
        self.assertEqual(total_jobs, 3)
        self.assertEqual(
            [(row["tag"], row["gpus"], row["jobs"]) for row in rows],
            [("#100", 12, 2), ("#200", 2, 1)],
        )

    def test_id_and_plain_tags_are_separate_buckets(self):
        jobs = [
            _job("j1", "run #100", 8),
            _job("j2", "run #ID100", 4),
            _job("j3", "run #id100", 2),  # normalized to #ID100
        ]
        rows, total_gpus, _ = aggregate_tags(jobs)
        self.assertEqual(
            [(row["tag"], row["gpus"], row["jobs"]) for row in rows],
            [("#100", 8, 1), ("#ID100", 6, 2)],
        )

    def test_only_running_jobs_count(self):
        jobs = [
            _job("j1", "run #100", 8, status="Running"),
            _job("j2", "run #100", 8, status="Pending"),
            _job("j3", "run #100", 8, status="Completed"),
            _job("j4", "run #100", 8, status="Starting"),
        ]
        rows, total_gpus, total_jobs = aggregate_tags(jobs)
        self.assertEqual((total_gpus, total_jobs), (8, 1))
        self.assertEqual(rows[0]["gpus"], 8)

    def test_display_status_takes_precedence(self):
        job = _job("j1", "run #100", 8, status="Pending")
        job["display_status"] = "Running"
        rows, total_gpus, _ = aggregate_tags([job])
        self.assertEqual(total_gpus, 8)

    def test_queue_filter(self):
        jobs = [
            _job("j1", "run #100", 8, queue="q1"),
            _job("j2", "run #100", 4, queue="q2"),
            _job("j3", "run #200", 2, queue="q2"),
        ]
        rows, total_gpus, total_jobs = aggregate_tags(jobs, queues={"q1"})
        self.assertEqual((total_gpus, total_jobs), (8, 1))
        self.assertEqual([row["tag"] for row in rows], ["#100"])
        rows, total_gpus, _ = aggregate_tags(jobs, queues={"q2"})
        self.assertEqual(total_gpus, 6)
        self.assertEqual([row["tag"] for row in rows], ["#100", "#200"])
        # Empty selection hides everything.
        rows, total_gpus, total_jobs = aggregate_tags(jobs, queues=set())
        self.assertEqual((rows, total_gpus, total_jobs), ([], 0, 0))

    def test_untagged_jobs_pinned_last(self):
        jobs = [
            _job("j1", "no tag", 1),
            _job("j2", "run #200", 2),
            _job("j3", "run #100", 8),
        ]
        rows, total_gpus, total_jobs = aggregate_tags(jobs)
        self.assertEqual(
            [row["tag"] for row in rows], ["#100", "#200", "(no tag)"]
        )
        self.assertTrue(rows[-1]["no_tag"])
        self.assertEqual((rows[-1]["gpus"], rows[-1]["jobs"]), (1, 1))
        self.assertEqual((total_gpus, total_jobs), (11, 3))

    def test_no_untagged_row_when_all_tagged(self):
        rows, _, _ = aggregate_tags([_job("j1", "run #100", 8)])
        self.assertEqual([row["tag"] for row in rows], ["#100"])

    def test_zero_and_missing_gpu_counts(self):
        jobs = [
            _job("j1", "run #100", None),
            _job("j2", "run #100", 0),
            _job("j3", "run #100", "x"),
        ]
        rows, total_gpus, total_jobs = aggregate_tags(jobs)
        self.assertEqual((total_gpus, total_jobs), (0, 3))
        self.assertEqual((rows[0]["gpus"], rows[0]["jobs"]), (0, 3))

    def test_job_list_holds_running_jobs_sorted_by_gpus(self):
        jobs = [
            _job("j1", "run #100", 2),
            _job("j2", "run #100", 8),
            _job("j3", "run #100", 4),
            _job("j4", "run #100", 16, status="Pending"),  # excluded
            _job("j5", "run #100", 32, queue="q2"),  # excluded by filter
        ]
        rows, _, _ = aggregate_tags(jobs, queues={"q1"})
        self.assertEqual(
            [job["job_name"] for job in rows[0]["job_list"]],
            ["j2", "j3", "j1"],
        )


class JobLabelTest(unittest.TestCase):
    def test_description_only(self):
        self.assertEqual(
            tags_screen._job_label(
                {"job_name": "lm-job-1", "job_desc": "train #100"}
            ),
            "train #100",
        )

    def test_missing_description_falls_back_to_name(self):
        self.assertEqual(
            tags_screen._job_label({"job_name": "lm-job-1", "job_desc": ""}),
            "lm-job-1",
        )
        self.assertEqual(tags_screen._job_label({}), "—")


class ShareSegmentsTest(unittest.TestCase):
    def test_widths_sum_to_bar_width(self):
        shares = [("a", 8), ("b", 4), ("c", 4)]
        segments = share_segments(shares, 79)
        self.assertEqual(sum(width for _, width in segments), 79)
        widths = dict(segments)
        self.assertGreater(widths["a"], widths["b"])
        self.assertEqual(widths["b"], widths["c"])

    def test_single_share_fills_bar(self):
        self.assertEqual(share_segments([("a", 3)], 10), [("a", 10)])

    def test_zero_total_and_zero_width(self):
        self.assertEqual(share_segments([("a", 0), ("b", 0)], 10), [("a", 0), ("b", 0)])
        self.assertEqual(share_segments([("a", 5)], 0), [("a", 0)])

    def test_proportional_rounding(self):
        segments = dict(share_segments([("a", 1), ("b", 2)], 9))
        self.assertEqual(segments, {"a": 3, "b": 6})

    def test_explicit_total_leaves_room_for_free(self):
        segments = dict(share_segments([("a", 8)], 32, total=32))
        self.assertEqual(segments["a"], 8)


class QueueCapacityTest(unittest.TestCase):
    def test_totals_summed_per_owner_queue(self):
        rows = [
            {"queue": "q1", "total": 8},
            {"queue": "q1", "total": 16},
            {"queue": "q2", "total": 8},
            {"queue": "—", "total": 4},
        ]
        self.assertEqual(queue_gpu_totals(rows), {"q1": 24, "q2": 8})

    def test_available_sums_selected_owner_queues(self):
        totals = {"q1": 24, "q2": 8}
        self.assertEqual(available_gpus(totals, {"q1"}), 24)
        self.assertEqual(available_gpus(totals, {"q1", "q2"}), 32)
        self.assertEqual(available_gpus(totals, None), 32)
        self.assertEqual(available_gpus(totals, set()), 0)

    def test_shared_is_not_double_counted(self):
        # The shared queue owns no nodes: selecting it alongside an owner
        # queue must not count the owner's GPUs twice.
        totals = {"q1": 24, "q2": 8}
        self.assertEqual(available_gpus(totals, {"q1", "shared"}), 32)
        self.assertEqual(available_gpus(totals, {"shared"}), 32)
        self.assertEqual(
            available_gpus(totals, {"q1", "shared"}, shared_queue="overlay"),
            24,
        )


class TagColorTest(unittest.TestCase):
    def setUp(self):
        tags_screen._tag_color_indices.clear()

    def test_color_is_stable_per_tag(self):
        first = tag_color_index("#100")
        self.assertEqual(tag_color_index("#100"), first)

    def test_distinct_tags_get_distinct_colors(self):
        indices = {tag_color_index(f"#{i}") for i in range(7)}
        self.assertEqual(len(indices), 7)

    def test_palette_cycles_after_exhaustion(self):
        for i in range(7):
            tag_color_index(f"#{i}")
        self.assertEqual(tag_color_index("#8") % 7, 0)


def _all_tabs():
    """Force the default all-tabs-enabled config for navigation tests."""
    return mock.patch("mtop.ui.tabs.cfg.tabs", None, create=True)


@patch("curses.color_pair", return_value=0)
@patch("curses.init_pair")
class TagsScreenTest(unittest.TestCase):
    def _stdscr(self, keys):
        stdscr = MagicMock()
        stdscr.getmaxyx.return_value = (24, 80)
        stdscr.getch.side_effect = keys
        return stdscr

    def test_tab_switch_returns_destination(
        self, mock_init_pair, mock_color_pair
    ):
        jobs = [
            _job("j1", "run #100", 8),
            _job("j2", "run #200", 4, queue="q2"),
        ]
        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": jobs}
        ):
            # '3' is the Jupyter tab with all tabs enabled.
            stdscr = self._stdscr([ord("3")])
            result = show_tags_screen(stdscr, "alloc", initial_queues={"q1"})
        self.assertEqual(result, "jupyter")

    def test_own_tab_number_stays_then_esc_returns_jobs(
        self, mock_init_pair, mock_color_pair
    ):
        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": []}
        ):
            # '5' is the Tags tab itself (ignored), then Esc goes back.
            stdscr = self._stdscr([ord("5"), 27])
            result = show_tags_screen(stdscr, "alloc")
        self.assertEqual(result, "jobs")

    def test_filter_menu_opens_on_tab_key(
        self, mock_init_pair, mock_color_pair
    ):
        jobs = [
            _job("j1", "run #100", 8, queue="q1"),
            _job("j2", "run #200", 4, queue="q2"),
        ]
        stdscr = self._stdscr([ord("\t"), 27])

        def fake_menu(screen, sections, selected, **kwargs):
            # Only draws after the menu closes are asserted below.
            stdscr.addstr.reset_mock()
            return {(0, "q2")}

        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": jobs}
        ), patch(
            "mtop.ui.tags_screen.show_filter_menu", side_effect=fake_menu
        ) as mock_menu:
            result = show_tags_screen(
                stdscr, "alloc", initial_queues={"q1", "q2"}
            )
        self.assertEqual(result, "jobs")
        sections = mock_menu.call_args.args[1]
        self.assertEqual(sections, [("Queues", ["q1", "q2"])])
        # The narrowed selection is applied live: only q2's tag remains.
        drawn = [call.args[2] for call in stdscr.addstr.mock_calls]
        self.assertTrue(any("#200" in text for text in drawn))
        self.assertFalse(any("#100" in text for text in drawn))
        self.assertTrue(any("queues: q2" in text for text in drawn))

    def test_ctrl_c_quits(self, mock_init_pair, mock_color_pair):
        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": []}
        ):
            stdscr = self._stdscr([3])
            result = show_tags_screen(stdscr, "alloc")
        self.assertEqual(result, "quit")

    def test_t_toggles_capacity_total(self, mock_init_pair, mock_color_pair):
        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                if self._target is not None:
                    self._target(*self._args)

        jobs = [_job("j1", "run #100", 8, queue="q1")]
        snapshot = {
            "nodes": [
                {"queue": "q1", "total": 16},
                {"queue": "q2", "total": 16},
            ],
            "error": None,
        }
        stdscr = self._stdscr([ord("T"), 27])
        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": jobs}
        ), patch(
            "mtop.ui.tags_screen.nodes.get_cluster_snapshot",
            return_value=snapshot,
        ) as mock_snapshot, patch(
            "mtop.ui.tags_screen.threading.Thread", SyncThread
        ):
            result = show_tags_screen(
                stdscr, "alloc", initial_queues={"q1", "q2"}
            )
        self.assertEqual(result, "jobs")
        mock_snapshot.assert_called_once()
        drawn = [call.args[2] for call in stdscr.addstr.mock_calls]
        # 8 GPUs used out of the 32 GPU capacity of q1+q2.
        self.assertTrue(any("8 / 32 GPUs used" in text for text in drawn))
        # The unused remainder is drawn as a dim segment.
        self.assertTrue(any("░" in text for text in drawn))

    def test_enter_expands_tag_and_opens_action_menu(
        self, mock_init_pair, mock_color_pair
    ):
        jobs = [
            _job("j1", "run #100", 8),
            _job("j2", "more #100", 4),
            _job("j3", "run #200", 2),
        ]
        # Enter on the tag row expands it, Down selects the first job,
        # Enter opens its action menu, Esc goes back.
        stdscr = self._stdscr([10, curses.KEY_DOWN, 10, 27])
        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": jobs}
        ), patch(
            "mtop.ui.tags_screen.show_action_menu"
        ) as mock_menu, patch(
            "mtop.ui.tags_screen.get_job_nodes", return_value=["node-1"]
        ):
            result = show_tags_screen(stdscr, "alloc", initial_queues={"q1"})
        self.assertEqual(result, "jobs")
        mock_menu.assert_called_once()
        job_list, index = mock_menu.call_args.args[:2]
        self.assertEqual([job["job_name"] for job in job_list], ["j1", "j2"])
        self.assertEqual(index, 0)
        drawn = [call.args[2] for call in stdscr.addstr.mock_calls]
        # The expanded tree shows description + GPUs for the tag's jobs.
        self.assertTrue(
            any("run #100" in text and "8 GPU" in text for text in drawn)
        )
        self.assertTrue(
            any("more #100" in text and "4 GPU" in text for text in drawn)
        )
        # Job names are not shown in the tree.
        self.assertFalse(any("run #100 (j1)" in text for text in drawn))

    def test_enter_on_tag_toggles_collapse(
        self, mock_init_pair, mock_color_pair
    ):
        jobs = [_job("j1", "run #100", 8)]
        # Enter expands, Enter on the same (still selected) tag collapses.
        stdscr = self._stdscr([10, 10, 27])
        with _all_tabs(), patch(
            "mtop.ui.tags_screen.list_jobs", return_value={"jobs": jobs}
        ), patch("mtop.ui.tags_screen.show_action_menu") as mock_menu:
            result = show_tags_screen(stdscr, "alloc")
        self.assertEqual(result, "jobs")
        mock_menu.assert_not_called()


if __name__ == "__main__":
    unittest.main()
