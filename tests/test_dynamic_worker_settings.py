import unittest
from unittest.mock import Mock, patch

import msgflow_dynamic_worker as worker


class DynamicWorkerSettingsTests(unittest.TestCase):
    def test_poll_period_stays_within_daily_apply_bound(self):
        self.assertLess(worker.CONFIG_CHECK_INTERVAL + 600 + 10, 24 * 60 * 60)

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get")
    def test_unchanged_response_keeps_current_interval(self, get, _token):
        get.return_value = Mock(status_code=304, headers={"ETag": '"fetch-interval-15"'})

        interval, etag = worker.get_fetch_interval(15, '"fetch-interval-15"')

        self.assertEqual(interval, 15)
        self.assertEqual(etag, '"fetch-interval-15"')
        self.assertEqual(get.call_args.kwargs["headers"]["If-None-Match"], '"fetch-interval-15"')
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get")
    def test_changed_response_updates_interval_and_etag(self, get, _token):
        response = Mock(status_code=200, headers={"ETag": '"fetch-interval-30"'})
        response.json.return_value = {"fetch_interval_seconds": 30}
        get.return_value = response

        interval, etag = worker.get_fetch_interval(15, '"fetch-interval-15"')

        self.assertEqual(interval, 30)
        self.assertEqual(etag, '"fetch-interval-30"')

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get", side_effect=TimeoutError("offline"))
    def test_error_retains_last_good_interval(self, _get, _token):
        interval, etag = worker.get_fetch_interval(30, '"fetch-interval-30"')

        self.assertEqual(interval, 30)
        self.assertEqual(etag, '"fetch-interval-30"')

    @patch.object(worker, "get_ingest_token", return_value="")
    @patch.object(worker.requests, "get")
    def test_missing_credential_does_not_make_public_request(self, get, _token):
        interval, etag = worker.get_fetch_interval(30, '"fetch-interval-30"')

        self.assertEqual(interval, 30)
        self.assertEqual(etag, '"fetch-interval-30"')
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
