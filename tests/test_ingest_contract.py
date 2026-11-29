import unittest

from ingest_contract import build_ingest_message, build_ingest_request


class IngestContractTests(unittest.TestCase):
    def test_build_ingest_message_uses_structured_arrays(self):
        message = build_ingest_message(
            " msg-1 ",
            "hello",
            "2026-06-19T01:02:03Z",
            images=[
                {"imageKey": "img-1", "ocrText": "text", "ocrStatus": "success"},
                {"imageKey": "img-2", "ocrStatus": "unknown"},
                {"imageKey": "img-3", "ocrStatus": "resource_deleted"},
            ],
            links=[
                {"url": "https://example.com/a", "urlType": "docx", "fetchStatus": "success"},
            ],
            ingested_at="2026-06-19T01:02:05Z",
        )

        self.assertEqual(message["feishuMsgId"], "msg-1")
        self.assertEqual(message["images"][0]["ocrStatus"], "success")
        self.assertEqual(message["images"][1]["ocrStatus"], "pending")
        self.assertEqual(message["images"][2]["ocrStatus"], "resource_deleted")
        self.assertEqual(message["links"][0]["url"], "https://example.com/a")
        self.assertEqual(message["ingestedAt"], "2026-06-19T01:02:05Z")

    def test_build_ingest_request_wraps_channel_and_messages(self):
        message = build_ingest_message("msg-1", "hello", "2026-06-19T01:02:03Z")
        payload = build_ingest_request(" channel-1 ", [message])

        self.assertEqual(payload["channelId"], "channel-1")
        self.assertEqual(payload["messages"], [message])
        self.assertNotIn("ingestedAt", message)

    def test_build_ingest_message_allows_image_only_content(self):
        message = build_ingest_message(
            "msg-1",
            "",
            "2026-06-19T01:02:03Z",
            images=[{"imageKey": "img-1", "ocrStatus": "pending"}],
        )

        self.assertEqual(message["content"], "")
        self.assertEqual(message["images"], [{"imageKey": "img-1", "ocrText": "", "ocrStatus": "pending"}])


if __name__ == "__main__":
    unittest.main()
