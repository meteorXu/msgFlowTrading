import json
import shutil
import tempfile
import unittest
from pathlib import Path

import state_store


class StateStoreCorruptOutboxTests(unittest.TestCase):
    def test_drop_expired_ocr_entries_uses_created_at_and_keeps_unknown_dates(self):
        now = state_store.datetime.datetime(2026, 10, 27, tzinfo=state_store.datetime.timezone.utc)
        keep, expired = state_store.drop_expired_ocr_entries(
            [
                {"imageKey": "old", "createdAt": "2026-10-19T23:59:59Z"},
                {"imageKey": "new", "createdAt": "2026-10-21T00:00:01Z"},
                {"imageKey": "unknown"},
            ],
            now=now,
            max_age_days=7,
        )

        self.assertEqual([entry["imageKey"] for entry in expired], ["old"])
        self.assertEqual([entry["imageKey"] for entry in keep], ["new", "unknown"])

    def test_load_ocr_retry_outbox_recovers_missing_content_quote_and_rewrites_file(self):
        original_state_dir = state_store.STATE_DIR
        td = Path.cwd() / f"tmp_state_store_test_{next(tempfile._get_candidate_names())}"
        try:
            td.mkdir(parents=True, exist_ok=True)
            state_store.STATE_DIR = td
            path = state_store.ocr_retry_outbox_path("channel-1")
            raw = (
                '[{"feishuMsgId": "msg-1", "messageId": "msg-1", "imageKey": "img-1", '
                '"content": "broken text, "createdAt": "2026-07-28T03:05:27Z", "attempts": 0}, '
                '{"feishuMsgId": "msg-2", "messageId": "msg-2", "imageKey": "img-2", '
                '"content": "", "createdAt": "2026-07-28T03:09:46Z", "attempts": 1}]'
            )
            path.write_text(raw, encoding="utf-8")

            recovered = state_store.load_ocr_retry_outbox("channel-1")

            self.assertEqual(len(recovered), 2)
            self.assertEqual(recovered[0]["feishuMsgId"], "msg-1")
            self.assertEqual(recovered[0]["content"], "broken text")
            self.assertEqual(recovered[1]["attempts"], 1)

            repaired = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(repaired), 2)
            self.assertEqual(repaired[0]["content"], "broken text")

            backups = list(td.glob("ocr_retry_outbox_channel-1.json.corrupt.*"))
            self.assertEqual(len(backups), 1)
        finally:
            state_store.STATE_DIR = original_state_dir
            shutil.rmtree(td, ignore_errors=True)

    def test_cleanup_zombie_entries_covers_retry_and_failed_outboxes(self):
        original_state_dir = state_store.STATE_DIR
        td = Path.cwd() / f"tmp_state_store_test_{next(tempfile._get_candidate_names())}"
        prefixes = ("ocr_retry_outbox_", "ocr_failed_outbox_")
        try:
            td.mkdir(parents=True, exist_ok=True)
            state_store.STATE_DIR = td
            for prefix in prefixes:
                (td / f"{prefix}channel-1.json").write_text(
                    json.dumps([
                        {"imageKey": "zombie", "attempts": 100},
                        {"imageKey": "live", "attempts": 99},
                    ]),
                    encoding="utf-8",
                )

            state_store.cleanup_zombie_ocr_outboxes()

            for prefix in prefixes:
                saved = json.loads((td / f"{prefix}channel-1.json").read_text(encoding="utf-8"))
                self.assertEqual([entry["imageKey"] for entry in saved], ["live"])
        finally:
            state_store.STATE_DIR = original_state_dir
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
