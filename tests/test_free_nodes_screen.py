import time
import unittest
from unittest.mock import MagicMock, patch

from mtop.ui.free_nodes_screen import _build_report_lines, show_free_nodes_screen


@patch("curses.color_pair", return_value=0)
class FreeNodesScreenTest(unittest.TestCase):
    def test_build_report_lines(self, mock_color_pair):
        data = {
            "gpu_per_node": 8,
            "allocation": "test-alloc",
            "queue": "test-queue",
            "node_count": 2,
            "rows": [
                {
                    "node": "node-1",
                    "own_used": 0,
                    "free_after_evict": 8,
                    "own_pods": [],
                    "shared_pods": [],
                },
                {
                    "node": "node-2",
                    "own_used": 2,
                    "free_after_evict": 6,
                    "own_pods": [
                        {
                            "gpu": 2,
                            "user": "alice",
                            "task": "job-1",
                            "is_notebook": False,
                        }
                    ],
                    "shared_pods": [],
                },
            ],
        }
        lines = _build_report_lines(data, job_labels={"job-1": "training job"})
        texts = [line[0] for line in lines]
        self.assertIn("Allocation: test-alloc", texts)
        self.assertIn("Queue: test-queue", texts)
        self.assertIn("Nodes in queue: 2  (16 GPU total)", texts)
        self.assertIn("   node-1", texts)
        self.assertIn("   node-2", texts)

    @patch("mtop.ui.free_nodes_screen.draw_tabs")
    @patch("mtop.ui.free_nodes_screen._fetch_report_lines")
    def test_show_free_nodes_screen_allows_switching_tab_during_loading(
        self, mock_fetch, mock_draw_tabs, mock_color_pair
    ):
        # Simulate slow network call in _fetch_report_lines
        def slow_fetch(*args, **kwargs):
            time.sleep(0.5)
            return [("report line", 0)], True

        mock_fetch.side_effect = slow_fetch
        mock_draw_tabs.return_value = 40

        stdscr = MagicMock()
        stdscr.getmaxyx.return_value = (24, 80)
        # return '3' immediately to switch to Jupyter tab while loading
        stdscr.getch.return_value = ord("3")

        start = time.time()
        res = show_free_nodes_screen(stdscr, "test-queue")
        elapsed = time.time() - start

        # Should return immediately without waiting for slow_fetch (0.5s)
        self.assertEqual(res, "jupyter")
        self.assertLess(elapsed, 0.3)
        mock_draw_tabs.assert_called_with(stdscr, 23, active="queue")


if __name__ == "__main__":
    unittest.main()
