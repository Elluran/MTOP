import unittest
from unittest.mock import patch

from mtop.utils import cached_background_thread, cooldown, reset_cached


class CacheTest(unittest.TestCase):
    def test_cache_is_keyed_by_arguments(self):
        calls = []

        @cached_background_thread(blocking_first=True)
        def value(key):
            calls.append(key)
            return key * 10

        self.assertEqual(value(1), 10)
        self.assertEqual(value(2), 20)
        self.assertEqual(calls, [1, 2])

    def test_reset(self):
        calls = []

        @cached_background_thread(blocking_first=True)
        def value():
            calls.append(1)
            return len(calls)

        self.assertEqual(value(), 1)
        reset_cached(value)
        self.assertEqual(value(), 2)

    def test_error_is_swallowed_and_returns_none(self):
        @cached_background_thread(blocking_first=True)
        def boom():
            raise ValueError("nope")

        with self.assertLogs(level="ERROR"):
            self.assertIsNone(boom())


class CooldownTest(unittest.TestCase):
    @patch("mtop.utils.time.time")
    def test_returns_cached_value_within_interval(self, mock_time):
        calls = []

        @cooldown(interval=5)
        def value():
            calls.append(1)
            return len(calls)

        mock_time.return_value = 100.0
        self.assertEqual(value(), 1)
        self.assertEqual(value(), 1)
        self.assertEqual(calls, [1])

    @patch("mtop.utils.time.time")
    def test_refreshes_after_interval(self, mock_time):
        calls = []

        @cooldown(interval=5)
        def value():
            calls.append(1)
            return len(calls)

        mock_time.return_value = 100.0
        self.assertEqual(value(), 1)
        mock_time.return_value = 106.0
        self.assertEqual(value(), 2)

    @patch("mtop.utils.time.time")
    def test_skip_waiting_if_none_runs_immediately(self, mock_time):
        calls = []

        @cooldown(interval=10_000, skip_waiting_if_none=True)
        def value():
            calls.append(1)
            return "ready"

        mock_time.return_value = 100.0
        self.assertEqual(value(), "ready")
        self.assertEqual(calls, [1])

    @patch("mtop.utils.time.time")
    def test_skip_waiting_if_none_calls_once_on_cold_cache(self, mock_time):
        """Cold cache must invoke the function exactly once, even with a
        realistic epoch timestamp (the second branch must not fire too)."""
        calls = []

        @cooldown(interval=10, skip_waiting_if_none=True)
        def value():
            calls.append(1)
            return "ready"

        mock_time.return_value = 1_780_000_000.0
        self.assertEqual(value(), "ready")
        self.assertEqual(calls, [1])

    @patch("mtop.utils.time.time")
    def test_cache_is_keyed_by_arguments(self, mock_time):
        calls = []

        @cooldown(interval=5)
        def value(key):
            calls.append(key)
            return key * 10

        mock_time.return_value = 100.0
        self.assertEqual(value(1), 10)
        self.assertEqual(value(2), 20)
        self.assertEqual(value(1), 10)
        self.assertEqual(calls, [1, 2])

    @patch("mtop.utils.time.time")
    def test_reset_cache_forces_recompute(self, mock_time):
        calls = []

        @cooldown(interval=5)
        def value():
            calls.append(1)
            return len(calls)

        mock_time.return_value = 100.0
        self.assertEqual(value(), 1)
        value.reset_cache()
        self.assertEqual(value(), 2)


if __name__ == "__main__":
    unittest.main()
