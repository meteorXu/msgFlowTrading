import unittest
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


if __name__ == "__main__":
    unittest.main()
