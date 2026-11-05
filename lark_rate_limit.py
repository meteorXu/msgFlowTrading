#!/usr/bin/env python3
"""飞书 API 调用限速闸门（跨进程令牌桶）。

为什么要这个
------------
飞书开放平台对「获取会话历史消息」``GET /open-apis/im/v1/messages`` 的频控是
**50 次/秒 且 1000 次/分钟**（等级 4，自建/商店应用一致）—— 两个上限是「或」的
关系，任一被触达即触发限流：HTTP 429 + 错误码 ``99991400``。

关键点：**lark-cli 的 raw ``api`` 子命令不做任何限速**。它是"HTTP 逃生通道"
（官方原话：Raw HTTP escape hatch），限速完全由开放平台侧兜底。也就是说
**超限是我们自己的责任**。

为什么令牌桶而不是简单限流
--------------------------
这个速率要同时满足两个约束：

    每分钟总量 ≤ 1000    →  长期平均 ≤ 16.7 次/秒
    每秒瞬时 ≤ 50        →  突发不能超过 50

一个令牌桶只要取 rate = 15 次/秒、burst = 20：
    - 长期平均 15 次/秒 = 900 次/分钟，留 10% 余量
    - 瞬时最多 20 个并发请求 = 20 QPS，在 50 以内
两个约束同时满足，不需要两套机制。

跨进程
------
档位通道各自 spawn ``msgflowtrading.py``，后者再为每个 task spawn 一个
``msgflow_worker.py`` —— 一次批处理可能有上百个进程在调飞书。所以闸门必须
跨进程生效，否则每个进程各自以为自己是唯一的调用方，限速形同虚设。

实现用 ``flock``（POSIX）/ ``msvcrt.locking``（Windows）保护一个状态文件，
与 ``channel_config_sync.config_file_lock`` 同一套原语。
"""

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"

# 官方频控：50 次/秒、1000 次/分钟。默认值留了余量。
DEFAULT_RATE_PER_SEC = 15.0
DEFAULT_BURST = 20.0


@contextmanager
def _file_lock(path):
    """跨进程互斥锁 —— 与 channel_config_sync.config_file_lock 同源。"""
    lock_path = Path(f"{path}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt

            lock_file.seek(0)
            if not lock_file.read(1):
                lock_file.seek(0)
                lock_file.write(b"0")
                lock_file.flush()
            # msvcrt.locking 从「当前文件位置」开始锁 —— 上面的 read(1) 会把
            # 位置推到 1，锁和解锁就落在不同字节上，解锁会 PermissionError。
            # 所以锁前必须显式回到 0。
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


class LarkRateLimiter:
    """跨进程令牌桶。"""

    def __init__(self, path=None, rate_per_sec=None, burst=None):
        self.path = Path(path) if path else STATE_DIR / "lark_rate_limit.json"
        self.rate = float(
            rate_per_sec
            if rate_per_sec is not None
            else os.environ.get("MSGFLOW_LARK_QPS", DEFAULT_RATE_PER_SEC)
        )
        self.burst = float(
            burst if burst is not None else os.environ.get("MSGFLOW_LARK_BURST", DEFAULT_BURST)
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read_state(self):
        try:
            with open(self.path, encoding="utf-8") as stream:
                state = json.load(stream)
            if isinstance(state, dict):
                return state
        except (OSError, ValueError):
            pass
        return {}

    def _write_state(self, state):
        # 刻意不 fsync —— 这个文件是临时状态，丢了就当桶是满的（宁可少限一点，
        # 也不能因为一次磁盘刷写把采集卡住）。原子替换已经保证不会读到半个文件。
        tmp = self.path.with_suffix(f".json.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def _try_consume(self):
        """尝试取一个令牌。返回 0 表示成功，否则返回需要等待的秒数。"""
        now = time.time()
        with _file_lock(self.path):
            state = self._read_state()
            try:
                tokens = float(state.get("tokens", self.burst))
            except (TypeError, ValueError):
                tokens = self.burst
            try:
                updated_at = float(state.get("updatedAt", now))
            except (TypeError, ValueError):
                updated_at = now
            try:
                paused_until = float(state.get("pausedUntil", 0))
            except (TypeError, ValueError):
                paused_until = 0

            # 冷却期（服务端真的返回了 429）优先于一切
            if paused_until > now:
                return paused_until - now

            elapsed = max(0.0, now - updated_at)
            tokens = min(self.burst, tokens + elapsed * self.rate)

            if tokens >= 1.0:
                self._write_state(
                    {"tokens": tokens - 1.0, "updatedAt": now, "pausedUntil": 0}
                )
                return 0.0

            # 取不到 —— 把补过票的状态写回去，让别的进程看到同一份配额
            self._write_state({"tokens": tokens, "updatedAt": now, "pausedUntil": 0})
            return (1.0 - tokens) / self.rate if self.rate > 0 else 1.0

    def acquire(self):
        """阻塞直到拿到一个令牌。"""
        while True:
            wait = self._try_consume()
            if wait <= 0:
                return True
            time.sleep(min(max(wait, 0.01), 1.0))

    def cooldown(self, seconds):
        """服务端真的返回了限频 —— 全局暂停一段时间，别再继续撞。"""
        now = time.time()
        until = now + max(1.0, float(seconds))
        with _file_lock(self.path):
            state = self._read_state()
            try:
                current = float(state.get("pausedUntil", 0))
            except (TypeError, ValueError):
                current = 0
            if current < until:
                self._write_state(
                    {
                        "tokens": 0.0,
                        "updatedAt": now,
                        "pausedUntil": until,
                    }
                )
        return until


_LIMITER = None


def get_limiter():
    """进程内单例 —— 状态在文件里，进程内不需要重复建。"""
    global _LIMITER
    if _LIMITER is None:
        _LIMITER = LarkRateLimiter()
    return _LIMITER
