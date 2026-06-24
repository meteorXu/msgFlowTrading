import unittest

from worker_chat_config import (
    normalize_ingest_batch_size,
    normalize_worker_chat_ids,
    parse_init_time_timestamp,
)


class WorkerChatConfigTests(unittest.TestCase):
    def test_normalize_worker_chat_ids_preserves_legacy_worker_behavior(self):
        chat_dict = {"chat_id": "oc_2", "chat_group_name": "group"}

        self.assertEqual(
            normalize_worker_chat_ids(["oc_1", chat_dict, 123, None]),
            [{"chat_id": "oc_1"}, chat_dict],
        )

    def test_normalize_worker_chat_ids_returns_empty_for_falsey_values(self):
        self.assertEqual(normalize_worker_chat_ids(None), [])
        self.assertEqual(normalize_worker_chat_ids([]), [])

    def test_parse_init_time_timestamp_preserves_worker_fallbacks(self):
        self.assertIsInstance(parse_init_time_timestamp("2026-06-25 09:30:00"), int)
        self.assertIsNone(parse_init_time_timestamp(""))
        self.assertIsNone(parse_init_time_timestamp("2026-06-25"))
        self.assertIsNone(parse_init_time_timestamp("bad-time"))

    def test_normalize_ingest_batch_size_clamps_and_falls_back(self):
        self.assertEqual(normalize_ingest_batch_size({"msgflowweb_ingest_batch_size": "5"}), 5)
        self.assertEqual(normalize_ingest_batch_size({"msgflowweb_ingest_batch_size": "0"}), 1)
        self.assertEqual(normalize_ingest_batch_size({"msgflowweb_ingest_batch_size": "bad"}), 20)
        self.assertEqual(normalize_ingest_batch_size(None), 20)


if __name__ == "__main__":
    unittest.main()
