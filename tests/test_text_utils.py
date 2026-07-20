import unittest

from mtop.text_utils import truncate_text, wrap_instance_type, wrap_text


class WrapTextTest(unittest.TestCase):
    def test_empty_returns_single_blank(self):
        self.assertEqual(wrap_text("", 10), [""])

    def test_wraps_to_width(self):
        self.assertEqual(wrap_text("one two three", 7), ["one two", "three"])

    def test_long_word_is_broken(self):
        wrapped = wrap_text("abcdefghij", 4)
        self.assertEqual(wrapped, ["abcd", "efgh", "ij"])
        self.assertTrue(all(len(line) <= 4 for line in wrapped))


class WrapInstanceTypeTest(unittest.TestCase):
    def test_packs_pieces_up_to_width(self):
        self.assertEqual(
            wrap_instance_type("a100plus.8gpu.80vG.96C.1456G", 14),
            ["a100plus.8gpu", "80vG.96C.1456G"],
        )

    def test_single_token_unchanged(self):
        self.assertEqual(wrap_instance_type("singletoken", 4), ["singletoken"])

    def test_each_piece_splits_when_too_narrow(self):
        self.assertEqual(
            wrap_instance_type("aaa.bbb.ccc", 1),
            ["aaa", "bbb", "ccc"],
        )


class TruncateTextTest(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(truncate_text("hello", 10), "hello")

    def test_exact_width_unchanged(self):
        self.assertEqual(truncate_text("hello", 5), "hello")

    def test_long_text_truncated_with_ellipsis(self):
        result = truncate_text("hello world", 8)
        self.assertEqual(result, "hello...")
        self.assertEqual(len(result), 8)


if __name__ == "__main__":
    unittest.main()
