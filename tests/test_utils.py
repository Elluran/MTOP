import unittest

from mtop.utils import cached_background_thread, cooldown, reset_cached


class CacheTest(unittest.TestCase):
    def test_cooldown_none_fallback_calls_source_once(self):
        calls = []

        @cooldown(interval=30, skip_waiting_if_none=True)
        def value():
            calls.append(1)
            return "ready"

        self.assertEqual(value(), "ready")
        self.assertEqual(calls, [1])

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


if __name__ == "__main__":
    unittest.main()
