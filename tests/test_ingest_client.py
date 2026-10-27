import unittest
from unittest.mock import Mock

from ingest_client import flush_ingest_queue, ingest_to_msgflowweb, sync_terminal_ocr_statuses


class IngestClientTests(unittest.TestCase):
    def test_missing_ingest_config_is_not_reported_as_success(self):
        self.assertFalse(ingest_to_msgflowweb(Mock(), "channel-1", [{"feishuMsgId": "m1"}], {}))

    def test_missing_ingest_config_keeps_outbox_messages(self):
        pending = [{"feishuMsgId": "m1", "content": "hello"}]

        self.assertFalse(flush_ingest_queue(Mock(), "channel-1", pending, {}))
        self.assertEqual(pending, [{"feishuMsgId": "m1", "content": "hello"}])

    def test_terminal_sync_posts_deduplicated_message_image_pairs(self):
        response = Mock(status_code=200)
        response.json.return_value = {"updated": 1}
        http = Mock()
        http.post.return_value = response

        ok = sync_terminal_ocr_statuses(
            http,
            [
                {"feishuMsgId": "msg-1", "imageKey": "img-1", "terminalReason": "resource_deleted"},
                {"feishuMsgId": "msg-1", "imageKey": "img-1", "terminalReason": "resource_deleted"},
                {"feishuMsgId": "msg-2", "imageKey": "img-1", "terminalReason": "resource_permission_failed"},
                {"feishuMsgId": "msg-3", "imageKey": "img-3", "terminalReason": "timeout"},
            ],
            {
                "msgflowweb_ingest_url": "https://msgflow.vip/api/ingest",
                "msgflowweb_ingest_token": "secret",
            },
        )

        self.assertTrue(ok)
        args, kwargs = http.post.call_args
        self.assertEqual(args[0], "https://msgflow.vip/api/internal/ocr-orphans")
        self.assertEqual(kwargs["json"]["entries"], [
            {"feishuMsgId": "msg-1", "imageKey": "img-1", "status": "resource_deleted"},
            {"feishuMsgId": "msg-2", "imageKey": "img-1", "status": "resource_permission_failed"},
        ])

    def test_terminal_sync_returns_false_when_endpoint_fails(self):
        response = Mock(status_code=503, text="unavailable")
        http = Mock()
        http.post.return_value = response

        self.assertFalse(sync_terminal_ocr_statuses(
            http,
            [{"feishuMsgId": "msg-1", "imageKey": "img-1", "terminalReason": "resource_deleted"}],
            {"msgflowweb_ingest_url": "https://msgflow.vip/api/ingest", "msgflowweb_ingest_token": "secret"},
        ))


if __name__ == "__main__":
    unittest.main()
