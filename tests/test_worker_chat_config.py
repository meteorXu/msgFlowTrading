import unittest

from worker_chat_config import normalize_worker_chat_ids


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


if __name__ == "__main__":
    unittest.main()
