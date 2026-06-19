import re
import unittest

from worker_message_pipeline import (
    build_failed_ocr_retry_entries,
    build_final_message_text,
    build_image_ingest_entries,
    collect_ingest_links,
)


class WorkerMessagePipelineTests(unittest.TestCase):
    def test_build_final_message_text_keeps_image_placeholder_when_no_text(self):
        self.assertEqual(build_final_message_text("", ["img-1"], {"img-1": None}), "[图片]")

    def test_build_final_message_text_appends_meaningful_ocr(self):
        self.assertEqual(
            build_final_message_text("正文", ["img-1"], {"img-1": "OCR文本"}),
            "正文\nOCR文本",
        )

    def test_collect_ingest_links_filters_raw_and_adds_clean_text_links(self):
        seen_urls = set()
        links, clean_count, changed = collect_ingest_links(
            [{"url": "https://blocked.example/a", "fetchStatus": "skipped"}],
            "正文 https://kept.example/b",
            seen_urls,
            [re.compile(r"https?://blocked\.example[^\s]*")],
        )

        self.assertEqual(clean_count, 1)
        self.assertTrue(changed)
        self.assertEqual([link["url"] for link in links], ["https://kept.example/b"])
        self.assertEqual(seen_urls, {"https://kept.example/b"})

    def test_build_image_ingest_entries_marks_pending_when_retry_enabled(self):
        self.assertEqual(
            build_image_ingest_entries(["img-1"], True, {"img-1": "OCR文本"}),
            [{"imageKey": "img-1", "ocrText": "", "ocrStatus": "pending"}],
        )

    def test_build_failed_ocr_retry_entries_skips_self_sufficient_text(self):
        entries, skipped = build_failed_ocr_retry_entries(
            "msg-1",
            ["img-1"],
            {"img-1": None},
            "提取码 1234 https://example.com",
            "2026-06-19T01:02:03Z",
            True,
            lambda _content: True,
        )

        self.assertEqual(entries, [])
        self.assertEqual(skipped, 1)


if __name__ == "__main__":
    unittest.main()
