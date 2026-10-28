import unittest

from worker_ocr_backfill import (
    build_failed_status_ingest_messages,
    coerce_ingest_images,
    format_ocr_backfill_time,
    log_msg_id,
)


class WorkerOcrBackfillTests(unittest.TestCase):
    def test_format_ocr_backfill_time_handles_iso_z_and_invalid_values(self):
        self.assertEqual(format_ocr_backfill_time("2026-06-24T01:02:03Z"), "2026-06-24 09:02:03")
        self.assertEqual(format_ocr_backfill_time("bad-time"), "bad-time")

    def test_coerce_ingest_images_accepts_lists_and_json_strings(self):
        self.assertEqual(
            coerce_ingest_images([{"imageKey": "img-1"}, "skip", {"imageKey": "img-2"}]),
            [{"imageKey": "img-1"}, {"imageKey": "img-2"}],
        )
        self.assertEqual(
            coerce_ingest_images('[{"imageKey":"img-1"},"skip"]'),
            [{"imageKey": "img-1"}],
        )
        self.assertEqual(coerce_ingest_images("{bad"), [])
        self.assertEqual(coerce_ingest_images(None), [])

    def test_log_msg_id_never_truncates(self):
        message_id = "om_1234567890abcdefghijklmnopqrstuvwxyz"
        self.assertEqual(log_msg_id(message_id), message_id)
        self.assertEqual(log_msg_id(""), "<missing>")

    def test_terminal_ocr_update_removes_source_labeled_image_placeholder(self):
        messages = build_failed_status_ingest_messages([
            {
                "feishuMsgId": "msg-labeled-placeholder",
                "imageKey": "img-1",
                "content": "【来源】：图片",
                "createdAt": "2026-10-29T01:02:03Z",
                "terminalReason": "resource_deleted",
            }
        ])

        self.assertEqual(messages[0]["content"], "")


if __name__ == "__main__":
    unittest.main()
