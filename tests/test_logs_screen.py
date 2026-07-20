import unittest

from mtop.ui.logs_screen import normalize_logs, wrap_logs


class NormalizeLogsTest(unittest.TestCase):
    def test_multiline_string_is_split(self):
        self.assertEqual(
            normalize_logs("line one\nline two"),
            ["line one", "line two"],
        )

    def test_empty_string_returns_single_entry(self):
        self.assertEqual(normalize_logs(""), [""])

    def test_list_is_stringified(self):
        self.assertEqual(normalize_logs([1, "two", 3.0]), ["1", "two", "3.0"])

    def test_other_values_are_json_dumped(self):
        self.assertEqual(
            normalize_logs({"a": 1}),
            ['{', '  "a": 1', '}'],
        )

    def test_non_ascii_is_preserved(self):
        self.assertEqual(normalize_logs({"msg": "héllo"}), ['{', '  "msg": "héllo"', '}'])


class WrapLogsTest(unittest.TestCase):
    def test_blank_lines_are_kept(self):
        self.assertEqual(
            wrap_logs(["first", "   ", "second"], 80),
            ["first", "", "second"],
        )

    def test_long_line_is_wrapped_to_width(self):
        wrapped = wrap_logs(["abcdefghij"], 6)
        self.assertEqual(wrapped, ["abcd", "efgh", "ij"])
        self.assertTrue(all(len(line) <= 4 for line in wrapped))

    def test_tiny_width_does_not_crash(self):
        self.assertEqual(wrap_logs(["ab"], 1), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
