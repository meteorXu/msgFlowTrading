import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from lease_lock import chat_file_lock


class LeaseLockTests(unittest.TestCase):
    def setUp(self):
        self.state_dir = Path.cwd() / f"tmp_lease_lock_{next(tempfile._get_candidate_names())}"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.state_dir, ignore_errors=True)

    def test_active_lease_is_not_taken_by_second_owner(self):
        with chat_file_lock(self.state_dir, "chat-1") as first:
            self.assertTrue(first)
            with chat_file_lock(self.state_dir, "chat-1") as second:
                self.assertFalse(second)

    def test_expired_lease_is_reclaimed_under_guard(self):
        lease_path = self.state_dir / "chat-1.lease.json"
        lease_path.write_text(
            json.dumps({"owner": "old", "expiresAtTs": 1}),
            encoding="utf-8",
        )

        with patch("lease_lock.time.time", return_value=100):
            with chat_file_lock(self.state_dir, "chat-1") as acquired:
                self.assertTrue(acquired)
                payload = json.loads(lease_path.read_text(encoding="utf-8"))
                self.assertNotEqual(payload["owner"], "old")

        self.assertFalse(lease_path.exists())
        self.assertTrue((self.state_dir / "chat-1.lease.lock").exists())


if __name__ == "__main__":
    unittest.main()
