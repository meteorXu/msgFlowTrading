import tempfile
import unittest
from pathlib import Path

from worker_url_seen import load_seen_urls, save_seen_urls


class WorkerUrlSeenTests(unittest.TestCase):
    def test_load_seen_urls_deduplicates_and_ignores_blank_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "urls.txt"
            path.write_text(
                "\nhttps://b.example\n\nhttps://a.example\nhttps://b.example\n",
                encoding="utf-8",
            )

            self.assertEqual(load_seen_urls(path), {"https://a.example", "https://b.example"})

    def test_load_seen_urls_compacts_when_limit_exceeded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "urls.txt"
            path.write_text("\n".join(["a", "b", "c", "d"]), encoding="utf-8")

            self.assertEqual(load_seen_urls(path, max_urls=3), {"c", "d"})

    def test_save_seen_urls_writes_stable_sorted_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "urls.txt"

            save_seen_urls(path, {"https://b.example", "https://a.example"})

            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "https://a.example\nhttps://b.example",
            )


if __name__ == "__main__":
    unittest.main()
