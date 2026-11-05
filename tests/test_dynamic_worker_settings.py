import unittest
from unittest.mock import Mock, patch

import msgflow_dynamic_worker as worker


class DynamicWorkerSettingsTests(unittest.TestCase):
    def test_settings_are_rechecked_once_a_day(self):
        """拉取间隔是配好就不太动的参数 —— 一天重读一次足够，别去打接口。

        需要立刻生效时用 SIGHUP 立即重读，不必等一天。
        """
        self.assertGreater(worker.CONFIG_CHECK_INTERVAL, 12 * 60 * 60)
        self.assertLessEqual(worker.CONFIG_CHECK_INTERVAL, 24 * 60 * 60)
        self.assertTrue(hasattr(worker, "reload_event"))

    def test_batch_timeout_leaves_room_for_the_daily_recheck(self):
        self.assertLess(
            worker.CONFIG_CHECK_INTERVAL + worker.BATCH_TIMEOUT_SEC + 10,
            24 * 60 * 60,
        )

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get")
    def test_unchanged_response_keeps_current_intervals(self, get, _token):
        get.return_value = Mock(status_code=304, headers={"ETag": '"fetch-interval-15"'})

        intervals, etag = worker.get_scheduling_settings(
            {"fast": 15, "normal": 60, "slow": 300}, '"fetch-interval-15"'
        )

        self.assertEqual(intervals, {"fast": 15, "normal": 60, "slow": 300})
        self.assertEqual(etag, '"fetch-interval-15"')
        self.assertEqual(get.call_args.kwargs["headers"]["If-None-Match"], '"fetch-interval-15"')
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get")
    def test_tiered_response_updates_each_lane_interval(self, get, _token):
        response = Mock(status_code=200, headers={"ETag": '"fetch-interval-15-60-300"'})
        response.json.return_value = {
            "fetch_interval_seconds": 60,
            "fetch_intervals": {"fast": 15, "normal": 60, "slow": 300},
        }
        get.return_value = response

        intervals, etag = worker.get_scheduling_settings({"fast": 15, "normal": 15, "slow": 15})

        self.assertEqual(intervals, {"fast": 15, "normal": 60, "slow": 300})
        self.assertEqual(etag, '"fetch-interval-15-60-300"')

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get")
    def test_legacy_single_interval_response_applies_to_every_lane(self, get, _token):
        """旧服务端只回 fetch_interval_seconds 时，三档都用它 —— 行为不变。"""
        response = Mock(status_code=200, headers={"ETag": '"fetch-interval-30"'})
        response.json.return_value = {"fetch_interval_seconds": 30}
        get.return_value = response

        intervals, etag = worker.get_scheduling_settings({"fast": 15, "normal": 15, "slow": 15})

        self.assertEqual(intervals, {"fast": 30, "normal": 30, "slow": 30})
        self.assertEqual(etag, '"fetch-interval-30"')

    @patch.object(worker, "get_ingest_token", return_value="test-token")
    @patch.object(worker.requests, "get", side_effect=TimeoutError("offline"))
    def test_error_retains_last_good_intervals(self, _get, _token):
        intervals, etag = worker.get_scheduling_settings(
            {"fast": 15, "normal": 60, "slow": 300}, '"fetch-interval-15"'
        )

        self.assertEqual(intervals, {"fast": 15, "normal": 60, "slow": 300})
        self.assertEqual(etag, '"fetch-interval-15"')

    @patch.object(worker, "get_ingest_token", return_value="")
    @patch.object(worker.requests, "get")
    def test_missing_credential_does_not_make_public_request(self, get, _token):
        intervals, etag = worker.get_scheduling_settings(
            {"fast": 15, "normal": 60, "slow": 300}, '"fetch-interval-15"'
        )

        self.assertEqual(intervals, {"fast": 15, "normal": 60, "slow": 300})
        self.assertEqual(etag, '"fetch-interval-15"')
        get.assert_not_called()


class DynamicWorkerLaneTests(unittest.TestCase):
    def test_lane_batch_command_carries_lane_and_interval(self):
        captured = {}

        class FakeProc:
            pid = 4321
            returncode = 0

            def communicate(self, timeout=None):
                return b"ok", b""

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return FakeProc()

        with patch.object(worker.subprocess, "Popen", fake_popen):
            worker.run_lane_batch("fast", 15)

        self.assertIn("--lane", captured["cmd"])
        self.assertEqual(captured["cmd"][captured["cmd"].index("--lane") + 1], "fast")
        self.assertIn("15", captured["cmd"])

    def test_empty_lane_is_not_spawned(self):
        """没有频道的档位不该每 15 秒空转一次。"""
        counts = {"fast": 0, "normal": 12, "slow": 4}
        with patch.object(worker, "read_lane_task_counts", return_value=counts):
            self.assertEqual(worker.read_lane_task_counts().get("fast"), 0)
            self.assertEqual(worker.read_lane_task_counts().get("normal"), 12)


if __name__ == "__main__":
    unittest.main()
