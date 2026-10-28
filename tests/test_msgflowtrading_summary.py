import unittest

from msgflowtrading import summarize_worker_output


class MsgflowTradingSummaryTests(unittest.TestCase):
    def test_separates_webhook_attempts_skips_and_ingest_counts(self):
        output = "\n".join(
            [
                "__FETCHED__ msg=m1",
                "__FETCHED__ msg=m2",
                "__PUSH_OK__",
                "__PUSH_FAIL__",
                "__PUSH_SKIP__",
                "[INGEST] -> msgflowweb 2 new, 3 skip, 0 ocr_image_update, 0 message_update",
                "[OCR] BATCH SUMMARY success=4 error=5",
                "success provider=siliconflow",
                "siliconflow breaker pause armed",
            ]
        )

        summary = summarize_worker_output([output])

        self.assertEqual(summary, {
            "fetched": 2,
            "pushed": 1,
            "push_failed": 1,
            "push_attempted": 2,
            "push_skipped": 1,
            "ingested": 2,
            "ingest_skipped": 3,
            "ocr_success": 1,
            "ocr_failed": 5,
            "quota_blocked": 1,
        })

    def test_empty_webhook_configuration_is_visible_as_skip(self):
        summary = summarize_worker_output(["__FETCHED__ msg=m1\n__PUSH_SKIP__ no webhook configured"])

        self.assertEqual(summary["push_attempted"], 0)
        self.assertEqual(summary["push_skipped"], 1)
        self.assertEqual(summary["pushed"], 0)


if __name__ == "__main__":
    unittest.main()
