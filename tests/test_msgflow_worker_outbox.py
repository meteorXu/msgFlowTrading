import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import msgflow_worker


class MsgflowWorkerOutboxTests(unittest.TestCase):
    def test_save_retry_outbox_preserves_entries_queued_during_failed_batch(self):
        original = [
            {"imageKey": "old-1", "attempts": 0},
            {"imageKey": "old-2", "attempts": 0},
        ]
        latest = original + [
            {"imageKey": "new-1", "attempts": 0},
            {"imageKey": "new-2", "attempts": 0},
        ]
        saved = []

        with patch.object(msgflow_worker, "load_ocr_retry_outbox", return_value=latest), \
             patch.object(msgflow_worker, "save_ocr_retry_outbox", side_effect=lambda _ch, entries: saved.extend(entries)):
            msgflow_worker._save_ocr_retry_outbox_preserving_new("channel-1", original, original)

        self.assertEqual([entry["imageKey"] for entry in saved], ["old-1", "old-2", "new-1", "new-2"])

    def test_save_retry_outbox_drops_processed_entries_but_preserves_new_entries(self):
        original = [
            {"imageKey": "done-1", "attempts": 0},
            {"imageKey": "retry-1", "attempts": 0},
        ]
        latest = original + [{"imageKey": "new-1", "attempts": 0}]
        desired = [{"imageKey": "retry-1", "attempts": 1}]
        saved = []

        with patch.object(msgflow_worker, "load_ocr_retry_outbox", return_value=latest), \
             patch.object(msgflow_worker, "save_ocr_retry_outbox", side_effect=lambda _ch, entries: saved.extend(entries)):
            msgflow_worker._save_ocr_retry_outbox_preserving_new("channel-1", original, desired)

        self.assertEqual([entry["imageKey"] for entry in saved], ["retry-1", "new-1"])
        self.assertEqual(saved[0]["attempts"], 1)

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
