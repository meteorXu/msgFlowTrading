import unittest

from ocr_retry_pipeline import process_ocr_retry_results


class OcrRetryPipelineTests(unittest.TestCase):
    def test_process_ocr_retry_results_builds_successful_ingest_payload(self):
        decision = process_ocr_retry_results(
            [
                {
                    "feishuMsgId": "msg-1",
                    "imageKey": "img-1",
                    "content": "原正文",
                    "createdAt": "2026-06-20T01:02:03Z",
                }
            ],
            {"img-1": "OCR文本"},
            {},
        )

        self.assertEqual(decision["still_pending"], [])
        self.assertEqual(decision["no_text_entries"], [])
        self.assertEqual(decision["filtered_entries"], [])
        self.assertEqual(decision["successful_ocr_texts"], {"msg-1": ["OCR文本"]})
        self.assertEqual(decision["successful_messages"], [
            {
                "feishuMsgId": "msg-1",
                "content": "原正文",
                "createdAt": "2026-06-20T01:02:03Z",
                "images": [{"imageKey": "img-1", "ocrText": "OCR文本", "ocrStatus": "success"}],
            }
        ])

    def test_successful_ocr_replaces_feishu_placeholder_in_ingest_payload(self):
        decision = process_ocr_retry_results(
            [
                {
                    "feishuMsgId": "msg-placeholder",
                    "imageKey": "img-placeholder",
                    "content": "请升级至最新版本客户端，以查看内容",
                    "createdAt": "2026-10-26T01:02:03Z",
                }
            ],
            {"img-placeholder": "图片中的实际正文"},
            {},
        )

        self.assertEqual(decision["successful_messages"][0]["content"], "")
        self.assertEqual(
            decision["successful_messages"][0]["images"],
            [{"imageKey": "img-placeholder", "ocrText": "图片中的实际正文", "ocrStatus": "success"}],
        )

    def test_successful_ocr_removes_source_labeled_image_placeholder(self):
        decision = process_ocr_retry_results(
            [
                {
                    "feishuMsgId": "msg-labeled-placeholder",
                    "imageKey": "img-labeled-placeholder",
                    "content": "【群主】：图片",
                    "createdAt": "2026-10-29T01:02:03Z",
                }
            ],
            {"img-labeled-placeholder": "OCR正文"},
            {"url_patterns": ["pan.baidu.com"]},
        )

        self.assertEqual(decision["successful_messages"][0]["content"], "")
        self.assertEqual(
            decision["successful_messages"][0]["images"],
            [{"imageKey": "img-labeled-placeholder", "ocrText": "OCR正文", "ocrStatus": "success"}],
        )

    def test_ocr_text_keeps_pan_baidu_link(self):
        decision = process_ocr_retry_results(
            [
                {
                    "feishuMsgId": "msg-pan",
                    "imageKey": "img-pan",
                    "content": "原正文",
                    "createdAt": "2026-10-29T01:02:03Z",
                }
            ],
            {"img-pan": "资料链接 https://pan.baidu.com/s/abc123"},
            {"url_patterns": ["pan.baidu.com"]},
        )

        self.assertEqual(
            decision["successful_messages"][0]["images"][0]["ocrText"],
            "资料链接 https://pan.baidu.com/s/abc123",
        )
        self.assertEqual(
            [link["url"] for link in decision["successful_messages"][0]["links"]],
            ["https://pan.baidu.com/s/abc123"],
        )

    def test_process_ocr_retry_results_increments_attempts_for_missing_text(self):
        decision = process_ocr_retry_results(
            [{"feishuMsgId": "msg-1", "imageKey": "img-1", "attempts": 2}],
            {"img-1": None},
            {},
        )

        self.assertEqual(decision["successful_messages"], [])
        self.assertEqual(decision["still_pending"][0]["attempts"], 3)

    def test_process_ocr_retry_results_classifies_no_text_marker(self):
        entry = {"feishuMsgId": "msg-1", "imageKey": "img-1", "attempts": 1}
        decision = process_ocr_retry_results(
            [entry],
            {"img-1": "NO_TEXT"},
            {},
            no_text_marker="NO_TEXT",
        )

        self.assertEqual(decision["no_text_entries"], [entry])
        self.assertEqual(decision["still_pending"], [])

    def test_process_ocr_retry_results_drops_text_filtered_to_empty(self):
        entry = {"feishuMsgId": "msg-1", "imageKey": "img-1"}
        decision = process_ocr_retry_results(
            [entry],
            {"img-1": "prp7878"},
            {},
        )

        self.assertEqual(decision["filtered_entries"], [entry])
        self.assertEqual(decision["successful_messages"], [])

    def test_process_ocr_retry_results_drops_channel_blacklisted_keyword(self):
        entry = {"feishuMsgId": "msg-game-spam", "imageKey": "img-game-spam"}
        decision = process_ocr_retry_results(
            [entry],
            {"img-game-spam": "活动通知 @修仙之路 心魔渊"},
            {},
            blocked_keywords=["@修仙之路"],
        )

        self.assertEqual(decision["keyword_filtered_entries"], [entry])
        self.assertEqual(decision["successful_messages"], [])

    def test_failed_ocr_stops_retrying_at_max_attempts(self):
        """到达上限的条目移出重试队列,防止同一张图无限重投。"""
        below = {"feishuMsgId": "msg-1", "imageKey": "img-1", "attempts": 2}
        at_limit = {"feishuMsgId": "msg-2", "imageKey": "img-2", "attempts": 3}
        over = {"feishuMsgId": "msg-3", "imageKey": "img-3", "attempts": 99}

        decision = process_ocr_retry_results(
            [below, at_limit, over],
            {"img-1": "", "img-2": "", "img-3": ""},
            {},
            max_attempts=4,
        )

        # attempts+1 后未到 4 的继续重试
        self.assertEqual(
            [(e["imageKey"], e["attempts"]) for e in decision["still_pending"]],
            [("img-1", 3)],
        )
        # attempts+1 后 >= 4 的转入 exhausted
        self.assertEqual(
            [(e["imageKey"], e["attempts"]) for e in decision["exhausted_entries"]],
            [("img-2", 4), ("img-3", 100)],
        )

    def test_max_attempts_does_not_block_successful_ocr(self):
        """attempts 很高但本次 OCR 成功的,仍要正常入库,不能被上限拦掉。"""
        entry = {"feishuMsgId": "msg-1", "imageKey": "img-1", "attempts": 99}
        decision = process_ocr_retry_results(
            [entry],
            {"img-1": "识别出的正文内容"},
            {},
            max_attempts=4,
        )

        self.assertEqual(len(decision["successful_messages"]), 1)
        self.assertEqual(decision["exhausted_entries"], [])
        self.assertEqual(decision["still_pending"], [])

    def test_retry_later_marker_not_counted_toward_max_attempts(self):
        """限流类 retry_later 不该消耗重试次数(不是图片本身的问题)。"""
        entry = {"feishuMsgId": "msg-1", "imageKey": "img-1", "attempts": 3}
        decision = process_ocr_retry_results(
            [entry],
            {"img-1": "RETRY_LATER"},
            {},
            retry_later_markers=["RETRY_LATER"],
            max_attempts=4,
        )

        self.assertEqual(decision["exhausted_entries"], [])
        self.assertEqual(len(decision["still_pending"]), 1)
        self.assertEqual(decision["still_pending"][0]["attempts"], 3)

    def test_deleted_resource_is_terminal_and_not_retried(self):
        entry = {"feishuMsgId": "msg-deleted", "imageKey": "img-deleted", "attempts": 5}
        decision = process_ocr_retry_results(
            [entry],
            {"img-deleted": "resource_deleted"},
            {},
        )

        self.assertEqual(decision["still_pending"], [])
        self.assertEqual(decision["exhausted_entries"], [])
        self.assertEqual(
            decision["resource_deleted_entries"],
            [{**entry, "terminalReason": "resource_deleted"}],
        )

    def test_permission_failure_is_terminal_and_not_retried(self):
        entry = {"feishuMsgId": "msg-denied", "imageKey": "img-denied"}
        decision = process_ocr_retry_results(
            [entry],
            {"img-denied": "resource_permission_failed"},
            {},
        )

        self.assertEqual(decision["still_pending"], [])
        self.assertEqual(
            decision["resource_permission_failed_entries"],
            [{**entry, "terminalReason": "resource_permission_failed"}],
        )


if __name__ == "__main__":
    unittest.main()
