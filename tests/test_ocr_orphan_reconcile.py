import datetime
import json
import unittest
from unittest.mock import mock_open, patch

from ocr_orphan_reconcile import OCR_ORPHAN_FETCH_LIMIT, reconcile_ocr_orphans


class OcrOrphanReconcileTests(unittest.TestCase):
    def test_requests_all_orphans_within_api_limit(self):
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"orphans": []},
        })()

        with (
            patch("builtins.open", mock_open(read_data=json.dumps({
                "msgflowweb_ingest_token": "test-token",
                "tasks": [],
            }))),
            patch("ocr_orphan_reconcile.requests.get", return_value=response) as get,
        ):
            reconcile_ocr_orphans("unused", lambda _config: "https://example.test")

        self.assertEqual(OCR_ORPHAN_FETCH_LIMIT, 20000)
        self.assertEqual(get.call_args.args[0], "https://example.test/api/internal/ocr-orphans")
        self.assertEqual(get.call_args.kwargs["params"], {"limit": 20000})

    def test_maps_orphan_by_channel_id_before_channel_name(self):
        # 样本日期必须是**最近**的：恢复窗口是 14 天（OCR_ORPHAN_RECOVER_DAYS），
        # 写死的日期过了窗口就进 expired_keys，测试会莫名其妙地失败。
        recent = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"orphans": [{
                "imageKey": "img-1",
                "feishuMsgId": "msg-1",
                "channelId": "channel-1",
                "channelName": "old-name",
                "content": "",
                "createdAt": recent,
            }]},
        })()

        with (
            patch("builtins.open", mock_open(read_data=json.dumps({
                "msgflowweb_ingest_token": "test-token",
                "tasks": [{"channelUuid": "channel-1", "group_name": "new-name"}],
            }))),
            patch("ocr_orphan_reconcile.requests.get", return_value=response),
            patch("msgflow_worker._enqueue_ocr_retry_entries") as enqueue,
            patch("state_store.load_ocr_retry_outbox", return_value=[]),
            patch("state_store.load_ocr_failed_outbox", return_value=[]),
        ):
            reconcile_ocr_orphans("unused", lambda _config: "https://example.test")

        enqueue.assert_called_once_with("channel-1", [{
            "feishuMsgId": "msg-1",
            "messageId": "msg-1",
            "imageKey": "img-1",
            "content": "",
            "createdAt": recent,
            "attempts": 0,
        }])

    def test_skips_images_already_exhausted_in_failed_outbox(self):
        """已经进低频重试层的图不再拉回主队列 —— 否则同一张图会被无限重试。"""
        recent = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"orphans": [{
                "imageKey": "img-1",
                "feishuMsgId": "msg-1",
                "channelId": "channel-1",
                "channelName": "chan",
                "content": "",
                "createdAt": recent,
            }]},
        })()

        with (
            patch("builtins.open", mock_open(read_data=json.dumps({
                "msgflowweb_ingest_token": "test-token",
                "tasks": [{"channelUuid": "channel-1", "group_name": "chan"}],
            }))),
            patch("ocr_orphan_reconcile.requests.get", return_value=response),
            patch("msgflow_worker._enqueue_ocr_retry_entries") as enqueue,
            patch("state_store.load_ocr_retry_outbox", return_value=[]),
            patch("state_store.load_ocr_failed_outbox", return_value=[{"imageKey": "img-1"}]),
        ):
            reconcile_ocr_orphans("unused", lambda _config: "https://example.test")

        enqueue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
