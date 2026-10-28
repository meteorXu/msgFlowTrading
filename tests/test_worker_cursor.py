import tempfile
import unittest
from pathlib import Path

from worker_cursor import (
    is_valid_create_time,
    parse_cursor_file,
    resume_start_time,
    should_advance_after_delivery,
    write_cursor_file,
    write_valid_cursor_file,
)


class WorkerCursorTests(unittest.TestCase):
    def test_parse_cursor_file_handles_missing_blank_legacy_and_canonical(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.txt"
            self.assertEqual(parse_cursor_file(missing), (None, None))

            blank = Path(td) / "blank.txt"
            blank.write_text("  \n", encoding="utf-8")
            self.assertEqual(parse_cursor_file(blank), (None, None))

            legacy = Path(td) / "legacy.txt"
            legacy.write_text("msg-1", encoding="utf-8")
            self.assertEqual(parse_cursor_file(legacy), ("msg-1", ""))

            canonical = Path(td) / "canonical.txt"
            canonical.write_text("msg-2|1719123456789", encoding="utf-8")
            self.assertEqual(parse_cursor_file(canonical), ("msg-2", "1719123456789"))

    def test_write_valid_cursor_file_requires_millisecond_create_time(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cursor.txt"

            self.assertFalse(write_valid_cursor_file(path, "msg-1", "2026-06-24 10:00"))
            self.assertFalse(path.exists())

            self.assertTrue(write_valid_cursor_file(path, "msg-1", "1719123456789"))
            self.assertEqual(path.read_text(encoding="utf-8"), "msg-1|1719123456789")

    def test_resume_start_time_advances_by_two_seconds(self):
        self.assertTrue(is_valid_create_time("1719123456789"))
        self.assertFalse(is_valid_create_time("2026-06-24 10:00"))
        self.assertEqual(resume_start_time("1719123456789"), "1719123458")
        self.assertIsNone(resume_start_time(""))

    def test_write_cursor_file_keeps_canonical_format(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cursor.txt"
            write_cursor_file(path, "msg-1", "1719123456789")
            self.assertEqual(path.read_text(encoding="utf-8"), "msg-1|1719123456789")

    def test_delivery_failure_blocks_cursor_advance_only_when_delivery_is_required(self):
        self.assertFalse(should_advance_after_delivery(True, True))
        self.assertTrue(should_advance_after_delivery(True, False))
        self.assertTrue(should_advance_after_delivery(False, True))


if __name__ == "__main__":
    unittest.main()
