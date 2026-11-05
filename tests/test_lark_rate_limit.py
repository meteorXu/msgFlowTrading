import os
import tempfile
import time
import unittest
from pathlib import Path

from lark_client import is_rate_limit_error, rate_limit_cooldown_seconds
from lark_rate_limit import LarkRateLimiter


class LarkRateLimiterTests(unittest.TestCase):
    def test_burst_is_allowed_without_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            limiter = LarkRateLimiter(
                path=Path(directory) / "bucket.json", rate_per_sec=1000.0, burst=5
            )
            started = time.time()
            for _ in range(5):
                limiter.acquire()
            self.assertLess(time.time() - started, 1.0)

    def test_rate_is_enforced_after_the_burst_is_spent(self):
        with tempfile.TemporaryDirectory() as directory:
            # rate=5/s、burst=2：取 10 个令牌至少要 (10-2)/5 = 1.6 秒。
            # 断言留 20% 余量 —— 每次调用的锁与文件 IO 开销会被算进
            # 令牌桶的「时间流逝」，实测值会比理论值略短。
            limiter = LarkRateLimiter(
                path=Path(directory) / "bucket.json", rate_per_sec=5.0, burst=2
            )
            started = time.time()
            for _ in range(10):
                limiter.acquire()
            elapsed = time.time() - started
            self.assertGreaterEqual(elapsed, (10 - 2) / 5 * 0.8)

    def test_two_limiters_on_the_same_file_share_one_budget(self):
        """跨进程共享 —— 两条档位通道各自 spawn 的 worker 进程必须共用同一份配额。"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bucket.json"
            # rate=2/s、burst=2：第一个限速器取走 2 个突发额度后，
            # 第二个必须等接近 0.5 秒才能拿到下一个 —— 说明配额是共享的。
            first = LarkRateLimiter(path=path, rate_per_sec=2.0, burst=2)
            second = LarkRateLimiter(path=path, rate_per_sec=2.0, burst=2)

            for _ in range(2):
                first.acquire()

            started = time.time()
            second.acquire()
            elapsed = time.time() - started
            self.assertGreaterEqual(elapsed, 0.35)

    def test_cooldown_blocks_further_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            limiter = LarkRateLimiter(
                path=Path(directory) / "bucket.json", rate_per_sec=1000.0, burst=100
            )
            limiter.cooldown(30)

            started = time.time()
            limiter.acquire()
            self.assertGreaterEqual(time.time() - started, 25.0)


class RateLimitDetectionTests(unittest.TestCase):
    def test_recognises_the_official_frequency_control_error_code(self):
        # 飞书开放平台：99991400「触发接口频控」
        self.assertTrue(is_rate_limit_error({"code": 99991400, "msg": "trigger frequency limit"}))
        self.assertTrue(is_rate_limit_error({"code": "99991400", "msg": "x"}))

    def test_recognises_http_429_shaped_errors(self):
        self.assertTrue(is_rate_limit_error({"code": -1, "msg": "too many requests"}))
        self.assertTrue(is_rate_limit_error({"code": -1, "msg": "rate limit exceeded"}))
        self.assertTrue(is_rate_limit_error({"code": -1, "msg": "触发频控"}))

    def test_does_not_mistake_other_errors_for_rate_limits(self):
        self.assertFalse(is_rate_limit_error({"code": 99991663, "msg": "token expired"}))
        self.assertFalse(is_rate_limit_error({"code": -2, "msg": "timeout (15s)"}))
        self.assertFalse(is_rate_limit_error({"code": 0, "msg": "success"}))

    def test_cooldown_is_bounded_and_reads_the_server_hint(self):
        self.assertEqual(rate_limit_cooldown_seconds({"msg": "请在 45 秒后重试"}), 45)
        self.assertEqual(rate_limit_cooldown_seconds({"msg": "generic"}), 30)
        self.assertLessEqual(rate_limit_cooldown_seconds({"msg": "9999 秒后重试"}), 300)


if __name__ == "__main__":
    unittest.main()
