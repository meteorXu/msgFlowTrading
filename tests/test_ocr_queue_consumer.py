import datetime
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ocr_queue_consumer
from ocr_queue_consumer import (
    _build_failed_status_ingest_messages,
    _discard_expired_ocr_entries,
    merge_retry_queue_after_batch,
    select_fair_ocr_jobs,
)


class OcrQueueConsumerTests(unittest.TestCase):
    @patch("ocr_queue_consumer._sync_terminal_image_statuses", return_value=True)
    @patch("ocr_queue_consumer.update_message_state")
    def test_expired_entries_are_synced_as_failed_and_removed(
        self, mock_update_state, mock_sync_status
    ):
        queue = [
            {"feishuMsgId": "old-msg", "imageKey": "old-img", "createdAt": "2026-10-01T00:00:00Z"},
            {"feishuMsgId": "new-msg", "imageKey": "new-img", "createdAt": "2026-10-27T00:00:00Z"},
        ]
        saved = []

        def load(_channel):
            return list(queue)

        def save(_channel, entries):
            saved.append(list(entries))

        result = _discard_expired_ocr_entries(
            {"channel-1": queue},
            {},
            {},
            load,
            save,
            "retry",
            now=datetime.datetime(2026, 10, 28, tzinfo=datetime.timezone.utc),
        )

        self.assertEqual([entry["imageKey"] for entry in result["channel-1"]], ["new-img"])
        self.assertEqual([entry["imageKey"] for entry in saved[0]], ["new-img"])
        mock_sync_status.assert_called_once()
        self.assertEqual(mock_sync_status.call_args.args[0][0]["terminalReason"], "failed")
        self.assertTrue(mock_update_state.called)

    def test_select_fair_ocr_jobs_round_robins_across_channels(self):
        queues = {
            "oc_a": [
                {"imageKey": "a1"},
                {"imageKey": "a2"},
                {"imageKey": "a3"},
            ],
            "oc_b": [
                {"imageKey": "b1"},
            ],
            "oc_c": [
                {"imageKey": "c1"},
                {"imageKey": "c2"},
            ],
        }

        selected_by_channel, selected_flat = select_fair_ocr_jobs(queues, batch_size=5)

        self.assertEqual(
            [image["imageKey"] for _channel, image in selected_flat],
            ["a1", "b1", "c1", "a2", "c2"],
        )
        self.assertEqual([item["imageKey"] for item in selected_by_channel["oc_a"]], ["a1", "a2"])
        self.assertEqual([item["imageKey"] for item in selected_by_channel["oc_b"]], ["b1"])
        self.assertEqual([item["imageKey"] for item in selected_by_channel["oc_c"]], ["c1", "c2"])

    def test_merge_retry_queue_after_batch_moves_retries_to_tail(self):
        rest = [
            {"imageKey": "newer-1"},
            {"imageKey": "newer-2"},
        ]
        still_pending = [
            {"imageKey": "stuck-1"},
            {"imageKey": "stuck-2"},
        ]

        merged = merge_retry_queue_after_batch(rest, still_pending)

        self.assertEqual(
            [item["imageKey"] for item in merged],
            ["newer-1", "newer-2", "stuck-1", "stuck-2"],
        )

    def test_lease_owned_by_current_process_checks_owner_pid(self):
        original_state_dir = ocr_queue_consumer.STATE_DIR
        td = Path.cwd() / f"tmp_ocr_consumer_test_{next(tempfile._get_candidate_names())}"
        try:
            td.mkdir(parents=True, exist_ok=True)
            ocr_queue_consumer.STATE_DIR = td
            lease_path = td / f"{ocr_queue_consumer.CONSUMER_LOCK_ID}.lease.json"

            lease_path.write_text(json.dumps({"ownerPid": os.getpid()}), encoding="utf-8")
            self.assertTrue(ocr_queue_consumer._lease_owned_by_current_process())

            lease_path.write_text(json.dumps({"ownerPid": os.getpid() + 1}), encoding="utf-8")
            self.assertFalse(ocr_queue_consumer._lease_owned_by_current_process())
        finally:
            ocr_queue_consumer.STATE_DIR = original_state_dir
            shutil.rmtree(td, ignore_errors=True)

    def test_build_failed_status_ingest_messages_groups_by_message(self):
        messages = _build_failed_status_ingest_messages([
            {
                "feishuMsgId": "m1",
                "imageKey": "img-1",
                "content": "alpha",
                "createdAt": "2026-08-04T08:50:09Z",
            },
            {
                "feishuMsgId": "m1",
                "imageKey": "img-2",
                "content": "alpha",
                "createdAt": "2026-08-04T08:50:09Z",
            },
            {
                "feishuMsgId": "m2",
                "imageKey": "img-3",
                "content": "",
                "createdAt": "2026-08-04T08:51:03Z",
            },
        ])

        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["feishuMsgId"], "m1")
        self.assertEqual(
            messages[0]["images"],
            [
                {"imageKey": "img-1", "ocrText": "", "ocrStatus": "failed"},
                {"imageKey": "img-2", "ocrText": "", "ocrStatus": "failed"},
            ],
        )
        self.assertEqual(messages[1]["feishuMsgId"], "m2")
        self.assertEqual(messages[1]["images"][0]["ocrStatus"], "failed")

    def test_build_failed_status_ingest_messages_clears_placeholder_and_marks_image_failed(self):
        messages = _build_failed_status_ingest_messages([
            {
                "feishuMsgId": "placeholder-msg",
                "imageKey": "img-1",
                "content": "\u8bf7\u5347\u7ea7\u81f3\u6700\u65b0\u7248\u672c\u5ba2\u6237\u7aef\uff0c\u4ee5\u67e5\u770b\u5185\u5bb9",
                "createdAt": "2026-10-26T05:37:04Z",
                "terminalReason": "resource_deleted",
            },
        ])

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["feishuMsgId"], "placeholder-msg")
        self.assertEqual(messages[0]["content"], "")
        self.assertEqual(messages[0]["images"], [
            {"imageKey": "img-1", "ocrText": "", "ocrStatus": "resource_deleted"},
        ])

    @patch("ocr_queue_consumer.report_admin_reprocess_entries")
    @patch("ocr_queue_consumer.ingest_to_msgflowweb", return_value=True)
    @patch("ocr_queue_consumer._sync_terminal_image_statuses", return_value=True)
    @patch("ocr_queue_consumer.update_message_state")
    def test_terminal_resource_failure_updates_state_and_database_status(
        self, mock_update_state, _mock_sync_status, mock_ingest, _mock_report
    ):
        entry = {
            "feishuMsgId": "msg-deleted",
            "imageKey": "img-deleted",
            "content": "card text",
            "createdAt": "2026-10-26T05:37:04Z",
            "terminalReason": "resource_deleted",
        }

        ocr_queue_consumer._record_terminal_download_failures(
            "channel-1", [entry], {}, "demo"
        )

        mock_update_state.assert_called_once_with(
            "channel-1",
            "msg-deleted",
            ocrStatus="ocr_resource_deleted",
            ocrTerminalReason="resource_deleted",
            ocrAttempts=None,
        )
        payload = mock_ingest.call_args.args[2]
        self.assertEqual(payload[0]["feishuMsgId"], "msg-deleted")
        self.assertEqual(payload[0]["content"], "card text")
        self.assertEqual(payload[0]["images"][0]["ocrStatus"], "resource_deleted")

    @patch("ocr_queue_consumer.report_admin_reprocess_entries")
    @patch("ocr_queue_consumer.ingest_to_msgflowweb", return_value=True)
    @patch("ocr_queue_consumer._sync_terminal_image_statuses", return_value=True)
    @patch("ocr_queue_consumer.update_message_state")
    def test_terminal_placeholder_is_cleared_before_ingest(
        self, _mock_update_state, mock_sync_status, mock_ingest, _mock_report
    ):
        entry = {
            "feishuMsgId": "msg-placeholder",
            "imageKey": "img-deleted",
            "content": "\u8bf7\u5347\u7ea7\u81f3\u6700\u65b0\u7248\u672c\u5ba2\u6237\u7aef\uff0c\u4ee5\u67e5\u770b\u5185\u5bb9",
            "createdAt": "2026-10-26T05:37:04Z",
            "terminalReason": "resource_deleted",
        }

        ocr_queue_consumer._record_terminal_download_failures("channel-1", [entry], {}, "demo")

        mock_sync_status.assert_called_once()
        payload = mock_ingest.call_args.args[2]
        self.assertEqual(payload[0]["content"], "")


    @patch("ocr_queue_consumer.save_ocr_retry_outbox_preserving_new")
    @patch("ocr_queue_consumer.save_ocr_failed_outbox")
    @patch("ocr_queue_consumer.load_ocr_failed_outbox", return_value=[])
    @patch("ocr_queue_consumer.ingest_to_msgflowweb", return_value=True)
    @patch("ocr_queue_consumer.report_admin_reprocess_entries")
    @patch("ocr_queue_consumer.update_message_state")
    @patch("ocr_queue_consumer.process_ocr_retry_results")
    def test_failed_queue_retry_later_is_terminally_discarded(
        self,
        mock_process,
        mock_update_state,
        _mock_report,
        _mock_ingest,
        _mock_load_failed,
        _mock_save_failed,
        mock_save_preserving,
    ):
        entry = {
            "feishuMsgId": "m1",
            "imageKey": "img-1",
            "content": "alpha",
            "createdAt": "2026-08-04T08:50:09Z",
            "attempts": 1,
        }
        mock_process.return_value = {
            "successful_messages": [],
            "successful_ocr_texts": {},
            "still_pending": [dict(entry, attempts=2)],
            "exhausted_entries": [],
            "no_text_entries": [],
            "filtered_entries": [],
        }
        mock_save_preserving.return_value = {"preserved": 0, "entries": []}

        processed = ocr_queue_consumer._handle_failed_channel_batch(
            "channel-1",
            [entry],
            [entry],
            {},
            {"global_filters": {}},
            {},
            {"group_name": "demo", "webhooks": []},
        )

        self.assertEqual(processed, 1)
        self.assertTrue(mock_update_state.called)
        save_args = mock_save_preserving.call_args.args
        self.assertEqual(save_args[2], [])

    @patch("ocr_queue_consumer.save_ocr_retry_outbox_preserving_new")
    @patch("ocr_queue_consumer.ingest_to_msgflowweb", return_value=True)
    @patch("ocr_queue_consumer.report_admin_reprocess_entries")
    @patch("ocr_queue_consumer.update_message_state")
    @patch("ocr_queue_consumer.process_ocr_retry_results")
    def test_main_queue_success_reports_admin_reprocess_result(
        self,
        mock_process,
        _mock_update_state,
        mock_report,
        _mock_ingest,
        mock_save_preserving,
    ):
        entry = {
            "feishuMsgId": "m1",
            "imageKey": "img-1",
            "content": "alpha",
            "createdAt": "2026-08-05T15:27:55Z",
            "attempts": 0,
            "adminReprocessRequestId": "req-1",
        }
        mock_process.return_value = {
            "successful_messages": [{
                "feishuMsgId": "m1",
                "images": [{"imageKey": "img-1", "ocrText": "done", "ocrStatus": "success"}],
            }],
            "successful_ocr_texts": {"img-1": "done"},
            "still_pending": [],
            "exhausted_entries": [],
            "no_text_entries": [],
            "filtered_entries": [],
        }
        mock_save_preserving.return_value = {"preserved": 0, "entries": []}

        processed = ocr_queue_consumer._handle_channel_batch(
            "channel-1",
            [entry],
            [entry],
            {"img-1": "done"},
            {"global_filters": {}},
            {},
            {"group_name": "demo", "webhooks": []},
            [],
        )

        self.assertEqual(processed, 1)
        mock_report.assert_any_call(
            [entry],
            "success",
            config_file=ocr_queue_consumer.CONFIG_FILE,
        )

    @patch("ocr_queue_consumer.save_ocr_retry_outbox_preserving_new")
    @patch("ocr_queue_consumer.save_ocr_failed_outbox")
    @patch("ocr_queue_consumer.load_ocr_failed_outbox", return_value=[])
    @patch("ocr_queue_consumer.ingest_to_msgflowweb", return_value=True)
    @patch("ocr_queue_consumer.report_admin_reprocess_entries")
    @patch("ocr_queue_consumer.update_message_state")
    @patch("ocr_queue_consumer.process_ocr_retry_results")
    def test_failed_queue_reports_admin_failure_result(
        self,
        mock_process,
        _mock_update_state,
        mock_report,
        _mock_ingest,
        _mock_load_failed,
        _mock_save_failed,
        mock_save_preserving,
    ):
        entry = {
            "feishuMsgId": "m1",
            "imageKey": "img-1",
            "content": "alpha",
            "createdAt": "2026-08-05T15:27:55Z",
            "attempts": 2,
            "adminReprocessRequestId": "req-1",
        }
        mock_process.return_value = {
            "successful_messages": [],
            "successful_ocr_texts": {},
            "still_pending": [entry],
            "exhausted_entries": [],
            "no_text_entries": [],
            "filtered_entries": [],
        }
        mock_save_preserving.return_value = {"preserved": 0, "entries": []}

        processed = ocr_queue_consumer._handle_failed_channel_batch(
            "channel-1",
            [entry],
            [entry],
            {},
            {"global_filters": {}},
            {},
            {"group_name": "demo", "webhooks": []},
        )

        self.assertEqual(processed, 1)
        mock_report.assert_any_call(
            [entry],
            "failed",
            "ocr_final_failed",
            config_file=ocr_queue_consumer.CONFIG_FILE,
        )


if __name__ == "__main__":
    unittest.main()
