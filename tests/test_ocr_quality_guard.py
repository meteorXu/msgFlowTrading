import unittest

from ocr_engine import _clean_ocr_text
from ocr_quality import classify_ocr_text, collapse_repeated_lines


class OcrQualityGuardTests(unittest.TestCase):
    def test_clean_ocr_text_collapses_punctuation_variant_repeats(self):
        raw = "\n".join([
            "same idea",
            "same idea,",
            "same idea,",
            "same idea,",
        ])
        self.assertEqual(_clean_ocr_text(raw), "same idea,")

    def test_classify_ocr_text_detects_near_duplicate_lines(self):
        raw = "\n".join([
            "same idea",
            "same idea,",
            "same idea,",
            "same idea,",
        ])
        self.assertEqual(classify_ocr_text(raw), "loop")

    def test_collapse_repeated_lines_keeps_longest_variant(self):
        raw = "\n".join([
            "profit locked",
            "profit locked",
            "profit locked!",
            "profit locked",
        ])
        self.assertEqual(collapse_repeated_lines(raw), "profit locked!")

    def test_collapse_repeated_lines_preserves_block_boundaries(self):
        raw = "first line\nfirst line\n\nsecond line\nsecond line"
        self.assertEqual(collapse_repeated_lines(raw), "first line\n\nsecond line")

    def test_clean_ocr_text_preserves_semantic_blank_lines(self):
        raw = (
            "speaker 12-08 19:10:58\n"
            "prose text\n\n"
            "next speaker 12-08 19:11:01\n"
            "next prose"
        )
        self.assertEqual(_clean_ocr_text(raw), raw)

    def test_clean_ocr_text_strips_prompt_echo_prefix(self):
        raw = "\n".join([
            "\u6211\u6ce8\u610f\u5230\u60a8\u8981\u6c42\u53ea\u8f93\u51fa\u56fe\u7247\u4e2d\u53ef\u89c1\u7684\u539f\u59cb\u6587\u5b57\uff0c\u4f46\u6211\u9700\u8981\u8bf4\u660e\u7684\u662f\u60a8\u63d0\u4f9b\u7684\u6587\u672c\u672c\u8eab\u5e76\u4e0d\u5b8c\u6574\u3002",
            "\u6211\u9700\u8981\u8bda\u5b9e\u5730\u544a\u77e5\u60a8\u8fd9\u4e2a\u60c5\u51b5\u3002",
            "\u6839\u636e\u60a8\u63d0\u4f9b\u7684\u6587\u672c\uff0c\u4ee5\u4e0b\u662f\u5b8c\u6574\u5185\u5bb9\uff1a",
            "ASML Q3 guide raised to 43-45bn euros.",
        ])
        self.assertEqual(_clean_ocr_text(raw), "ASML Q3 guide raised to 43-45bn euros.")

    def test_classify_ocr_text_rejects_prompt_echo(self):
        raw = "\n".join([
            "\u6211\u6ce8\u610f\u5230\u60a8\u8981\u6c42\u53ea\u8f93\u51fa\u56fe\u7247\u4e2d\u53ef\u89c1\u7684\u539f\u59cb\u6587\u5b57\u3002",
            "\u6211\u9700\u8981\u8bda\u5b9e\u5730\u544a\u77e5\u60a8\u8fd9\u4e2a\u60c5\u51b5\u3002",
            "\u6839\u636e\u60a8\u63d0\u4f9b\u7684\u6587\u672c\uff0c\u4ee5\u4e0b\u662f\u5b8c\u6574\u5185\u5bb9\uff1a",
            "ASML Q3 guide raised to 43-45bn euros.",
        ])
        self.assertEqual(classify_ocr_text(raw), "prompt_echo")


if __name__ == "__main__":
    unittest.main()
