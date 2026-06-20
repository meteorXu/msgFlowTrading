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


if __name__ == "__main__":
    unittest.main()
