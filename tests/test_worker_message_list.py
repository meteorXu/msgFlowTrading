import unittest

from worker_message_list import (
    build_message_list_params,
    has_invalid_message_list_params,
    initial_message_start_time,
)


class WorkerMessageListTests(unittest.TestCase):
    def test_initial_message_start_time_prefers_cursor_resume(self):
        self.assertEqual(initial_message_start_time("1719123456789", 1719000000), "1719123458")

    def test_initial_message_start_time_falls_back_to_ts(self):
        self.assertEqual(initial_message_start_time("", 1719000000), "1719000000")
        self.assertIsNone(initial_message_start_time("", None))

    def test_build_message_list_params_uses_page_token_first(self):
        params, next_start_time = build_message_list_params("oc_123", "page-1", "1719123458")
        self.assertEqual(params["page_token"], "page-1")
        self.assertNotIn("start_time", params)
        self.assertEqual(params["sort_type"], "ByCreateTimeAsc")
        self.assertEqual(params["card_msg_content_type"], "raw_card_content")
        self.assertEqual(params["with_sender_name"], "true")
        self.assertNotIn("direction", params)
        self.assertEqual(next_start_time, "1719123458")

    def test_build_message_list_params_consumes_start_time_once(self):
        params, next_start_time = build_message_list_params("oc_123", "", "1719123458")
        self.assertEqual(params["start_time"], "1719123458")
        self.assertIsNone(next_start_time)

    def test_build_message_list_params_supports_descending_latest_query(self):
        params, _ = build_message_list_params("oc_123", "", None, sort_type="ByCreateTimeDesc")
        self.assertEqual(params["sort_type"], "ByCreateTimeDesc")

    def test_invalid_message_list_params_detects_conflict(self):
        self.assertTrue(has_invalid_message_list_params({"start_time": "1", "page_token": "p"}))
        self.assertFalse(has_invalid_message_list_params({"start_time": "1"}))


if __name__ == "__main__":
    unittest.main()
