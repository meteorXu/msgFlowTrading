import unittest
import tempfile
from pathlib import Path

import msgflow_worker


class MsgflowWorkerOutboxTests(unittest.TestCase):
    def test_ocr_outbox_compatibility_aliases_keep_original_contract(self):
        self.assertEqual(msgflow_worker._ocr_retry_entry_key({"imageKey": "img-1"}), "img-1")
        self.assertIsNone(msgflow_worker._ocr_retry_entry_key(None))

        merged = msgflow_worker._merge_ocr_retry_entries(
            [{"imageKey": "img-1", "attempts": 0}],
            [{"imageKey": "img-1", "attempts": 1}, {"imageKey": "img-2", "attempts": 0}],
        )
        self.assertEqual([entry["imageKey"] for entry in merged], ["img-1", "img-2"])
        self.assertEqual(merged[0]["attempts"], 1)

    def test_ocr_backfill_compatibility_aliases_keep_original_contract(self):
        self.assertEqual(msgflow_worker._log_msg_id("full-message-id-1234567890"), "full-message-id-1234567890")
        self.assertEqual(msgflow_worker._log_msg_id(None), "<missing>")
        self.assertEqual(
            msgflow_worker._coerce_ingest_images('[{"imageKey":"img-1"},"skip"]'),
            [{"imageKey": "img-1"}],
        )

    def test_chat_config_compatibility_alias_keeps_original_contract(self):
        entry = {"chat_id": "oc_2", "chat_group_name": "group"}
        self.assertEqual(
            msgflow_worker._normalize_chat_ids(["oc_1", entry, 123]),
            [{"chat_id": "oc_1"}, entry],
        )

    def test_cursor_compatibility_aliases_keep_original_contract(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cursor.txt"

            self.assertEqual(msgflow_worker._parse_cursor(path), (None, None))

            path.write_text("msg-legacy", encoding="utf-8")
            self.assertEqual(msgflow_worker._parse_cursor(path), ("msg-legacy", ""))

            msgflow_worker._write_cursor(path, "msg-1", "1719123456789")
            self.assertEqual(path.read_text(encoding="utf-8"), "msg-1|1719123456789")
            self.assertEqual(msgflow_worker._parse_cursor(path), ("msg-1", "1719123456789"))


if __name__ == "__main__":
    unittest.main()
