"""
ocr_engine.py - 图片 OCR 引擎(双路由 + 兜底 + 熔断 + 缓存 + 结构化日志)

路由策略:
- 主路:SiliconFlow PaddleOCR-VL-1.5,90s 业务超时 + 质量门控。
- 兜底:仅 Paddle 已尝试但不可用时走 MiniMax-M3,包括 90s 超时、空/None 结果、结果截断或接口异常。
- Paddle 重复循环幻觉(LOOP)只拒绝本次结果,不入库、不缓存、不自动转 MiniMax。

可靠性:
- MiniMax 额度熔断:命中 2056/1033 后全局暂停,按 reset 时间/5h 窗口/日切恢复。
- SiliconFlow 轻量熔断:连续 5xx/429 后短暂暂停。
- 内容哈希缓存:同图(image_key 变了也认内容)不重复 OCR。
- 每次尝试写结构化事件日志 logs/ocr_events_YYYY-MM-DD.jsonl,便于排查与回放。

缺 SiliconFlow key 时不自动绕过主路,需先修复 Paddle 配置。
"""

import base64
import concurrent.futures
import datetime
import difflib
import json
import os
import re
import sys
import threading
import time as _time
import traceback
import unicodedata
from collections import deque
from pathlib import Path

import requests
from ocr_cache import cache_get as _cache_get
from ocr_image_pipeline import _compress_image
from ocr_cache import cache_put as _cache_put
from ocr_cache import image_sha256 as _image_sha256
from image_meta import image_meta as _image_meta, is_extreme_long_image as _is_extreme_long_image
from ocr_logging import (
    get_llm_count_today as _get_llm_count_today,
    increment_llm_count as _increment_llm_count,
    llm_log as _llm_log,
    ocr_event as _ocr_event,
    ocr_log as _ocr_log,
)
from ocr_quality import (
    classify_ocr_text as _classify_ocr_text,
    collapse_repeated_lines as _collapse_repeated_lines,
)

try:
    import wm_remove as _wm  # OpenCV 去红水印(仅小聊天图;缺 cv2 时下方自动降级)
except Exception:
    _wm = None

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
OCR_MAX_WORKERS = int(os.environ.get("OCR_MAX_WORKERS", "6"))
OCR_TIMEOUT_SEC = int(os.environ.get("OCR_TIMEOUT_SEC", "90"))
# 主路(Paddle)业务超时:超过即放弃,转兜底。是"业务阈值"而非"模型判死线"。
OCR_PRIMARY_TIMEOUT_SEC = int(os.environ.get("OCR_PRIMARY_TIMEOUT_SEC", "90"))
OCR_MINIMAX_FALLBACK_ENABLED = os.environ.get(
    "OCR_MINIMAX_FALLBACK_ENABLED", "0"
) not in ("0", "false", "False", "")
DEFAULT_MINIMAX_OCR_MODEL = "MiniMax-M3"
DEFAULT_SILICONFLOW_OCR_MODEL = "PaddlePaddle/PaddleOCR-VL-1.5"
SILICONFLOW_URL = os.environ.get("SILICONFLOW_URL", "https://api.siliconflow.cn/v1/chat/completions")
SILICONFLOW_OCR_MODEL = os.environ.get("SILICONFLOW_OCR_MODEL", DEFAULT_SILICONFLOW_OCR_MODEL)

# 独立并发上限(优化点:Paddle / MiniMax 各自限流)
OCR_PADDLE_MAX_WORKERS = int(os.environ.get("OCR_PADDLE_MAX_WORKERS", "6"))
OCR_MINIMAX_MAX_WORKERS = int(os.environ.get("OCR_MINIMAX_MAX_WORKERS", "4"))
_paddle_semaphore = threading.Semaphore(OCR_PADDLE_MAX_WORKERS)
_minimax_semaphore = threading.Semaphore(OCR_MINIMAX_MAX_WORKERS)

# SiliconFlow 客户端限流(RPM + TPM)。官方上限:RPM≤1000、TPM≤80000。
# 因为 worker 的全局 OCR 租约(__ocr_global_minimax__)保证任意时刻只有一个进程在跑 OCR,
# 所以"进程内"滑动窗口即可约束"全局"速率。留 10%+ 余量,撞限前主动等待,把 429 熔断降为兜底。
OCR_SF_RPM_LIMIT = int(os.environ.get("OCR_SF_RPM_LIMIT", "800"))
OCR_SF_TPM_LIMIT = int(os.environ.get("OCR_SF_TPM_LIMIT", "64000"))
OCR_SF_TOKEN_RESERVE = int(os.environ.get("OCR_SF_TOKEN_RESERVE", "2500"))  # 调用前预占,响应后按实际 usage 校正
OCR_SF_RATE_MAX_WAIT = int(os.environ.get("OCR_SF_RATE_MAX_WAIT", "20"))    # 等待上限,超过则放行(交给 429 熔断兜底)


_SF_RATE_FILE = STATE_DIR / "sf_rate_window.json"
_SF_RATE_LOCK_FILE = STATE_DIR / "sf_rate_window.lock"
_SF_LOCK_STALE_SEC = 5


class _SlidingRateLimiter:
    """跨进程 60s 滑动窗口,同时约束请求数(RPM)与 token 数(TPM)。

    放开全局 OCR 租约后,多个 worker 子进程会并行 OCR,所以限流状态必须持久化到文件
    (而非进程内),才能"统一控速"。用一个 lock 文件做读改写互斥;fail-open:抢不到锁
    或文件异常时直接放行,绝不卡住流水线(过冲由 429 熔断兜底)。
    """

    def __init__(self):
        self._lock = threading.Lock()   # 进程内线程间的轻量互斥(减少文件锁争用)
        self._counter = 0

    def _next_rid(self):
        with self._lock:
            self._counter += 1
            return f"{os.getpid()}-{threading.get_ident()}-{self._counter}"

    def _flock(self):
        start = _time.time()
        while _time.time() - start < 3:
            try:
                fd = os.open(str(_SF_RATE_LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                return True
            except FileExistsError:
                try:
                    if _time.time() - os.path.getmtime(_SF_RATE_LOCK_FILE) > _SF_LOCK_STALE_SEC:
                        os.unlink(_SF_RATE_LOCK_FILE)
                        continue
                except OSError:
                    pass
                _time.sleep(0.01)
            except PermissionError:
                # Windows 特有:多进程抢锁时文件处于"pending delete"等状态,
                # O_CREAT|O_EXCL 可能抛 PermissionError 而非 FileExistsError。当作锁忙重试,绝不冒泡。
                _time.sleep(0.01)
            except OSError:
                # 其它文件系统瞬时错误,同样当锁忙重试,不阻断 OCR(限流 fail-open)
                _time.sleep(0.01)
        return False

    def _funlock(self):
        try:
            os.unlink(_SF_RATE_LOCK_FILE)
        except OSError:
            pass

    def _read(self, now):
        try:
            return [e for e in json.loads(_SF_RATE_FILE.read_text(encoding="utf-8")) if now - e[0] <= 60]
        except Exception:
            return []

    def _write(self, window):
        tmp = _SF_RATE_FILE.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(window), encoding="utf-8")
            tmp.replace(_SF_RATE_FILE)
        except Exception:
            pass

    def acquire(self, reserve):
        rid = self._next_rid()
        start = _time.time()
        while True:
            if self._flock():
                try:
                    now = _time.time()
                    window = self._read(now)
                    reqs = len(window)
                    toks = sum(e[1] for e in window)
                    if (reqs < OCR_SF_RPM_LIMIT and toks + reserve <= OCR_SF_TPM_LIMIT) \
                            or (now - start) >= OCR_SF_RATE_MAX_WAIT:
                        window.append([now, reserve, rid])
                        self._write(window)
                        return rid, now - start
                finally:
                    self._funlock()
            elif (_time.time() - start) >= OCR_SF_RATE_MAX_WAIT:
                return rid, _time.time() - start  # fail-open
            _time.sleep(0.15)

    def reconcile(self, rid, actual_tokens):
        if not self._flock():
            return
        try:
            now = _time.time()
            window = self._read(now)
            for e in window:
                if len(e) > 2 and e[2] == rid:
                    e[1] = max(0, int(actual_tokens or 0))
                    break
            self._write(window)
        finally:
            self._funlock()


_sf_rate_limiter = _SlidingRateLimiter()

# Legacy thresholds kept for env compatibility. The current OCR route no longer pre-skips Paddle.
# 注意:worker 在下载阶段已把 >500KB 的图压到 ≤2048px,所以引擎拿到的图很少是绝对大图;
# "长图"按长宽比界定才有效(细长截图压缩后仍保留比例)。Paddle 主路超时是最终安全网。
OCR_PRIMARY_SKIP_BYTES = int(os.environ.get("OCR_PRIMARY_SKIP_BYTES", str(1024 * 1024)))   # 压缩后 >1MB = 极密集
OCR_PRIMARY_SKIP_DIM = int(os.environ.get("OCR_PRIMARY_SKIP_DIM", "2400"))                  # 长边 >2400px(抓未压缩大图)
OCR_PRIMARY_SKIP_ASPECT = float(os.environ.get("OCR_PRIMARY_SKIP_ASPECT", "3.5"))           # 长宽比 ≥3.5 = 长图
OCR_PRIMARY_SKIP_ASPECT_MIN_LONG = int(os.environ.get("OCR_PRIMARY_SKIP_ASPECT_MIN_LONG", "1800"))  # 且长边 ≥1800px
# 慢 channel 名单(channel_uuid 或 channel_name,逗号分隔):这些频道**只跳过长图**走 MiniMax,
# 小图仍走 Paddle(避免把整频道的小图也推给 MiniMax)。
OCR_LONG_SPLIT_ENABLED = os.environ.get("OCR_LONG_SPLIT_ENABLED", "1") not in ("0", "false", "False", "")
OCR_LONG_SPLIT_ASPECT = float(os.environ.get("OCR_LONG_SPLIT_ASPECT", "6"))
OCR_LONG_SPLIT_MIN_LONG = int(os.environ.get("OCR_LONG_SPLIT_MIN_LONG", "3000"))
OCR_LONG_SPLIT_SEG_HEIGHT = int(os.environ.get("OCR_LONG_SPLIT_SEG_HEIGHT", "1200"))
OCR_LONG_SPLIT_OVERLAP = int(os.environ.get("OCR_LONG_SPLIT_OVERLAP", "100"))
OCR_LONG_SPLIT_TARGET_WIDTH = int(os.environ.get("OCR_LONG_SPLIT_TARGET_WIDTH", "1100"))
OCR_LONG_SPLIT_MAX_SCALE = float(os.environ.get("OCR_LONG_SPLIT_MAX_SCALE", "3"))
OCR_LONG_SPLIT_MAX_SEGMENTS = int(os.environ.get("OCR_LONG_SPLIT_MAX_SEGMENTS", "16"))
OCR_LONG_SPLIT_MIN_SUB_HEIGHT = int(os.environ.get("OCR_LONG_SPLIT_MIN_SUB_HEIGHT", "450"))
OCR_LONG_SPLIT_MAX_DEPTH = int(os.environ.get("OCR_LONG_SPLIT_MAX_DEPTH", "3"))
OCR_LONG_SPLIT_SUB_OVERLAP = int(os.environ.get("OCR_LONG_SPLIT_SUB_OVERLAP", "40"))
OCR_LONG_SPLIT_BOUNDARY_RESCUE_PAD = int(os.environ.get("OCR_LONG_SPLIT_BOUNDARY_RESCUE_PAD", "220"))
OCR_LONG_JOB_MAX_WORKERS = int(os.environ.get("OCR_LONG_JOB_MAX_WORKERS", "1"))

_long_image_job_limit = max(1, OCR_LONG_JOB_MAX_WORKERS)
_long_image_job_semaphore = threading.Semaphore(_long_image_job_limit)


def _sync_long_job_scheduler():
    global _long_image_job_limit, _long_image_job_semaphore
    new_limit = max(1, OCR_LONG_JOB_MAX_WORKERS)
    if new_limit != _long_image_job_limit:
        _long_image_job_limit = new_limit
        _long_image_job_semaphore = threading.Semaphore(new_limit)

OCR_PADDLE_SKIP_CHANNELS = {
    s.strip() for s in os.environ.get("OCR_PADDLE_SKIP_CHANNELS", "").split(",") if s.strip()
}
# 慢 channel 的"长图"判据:长边 > 此值即跳过 Paddle(默认 900,抓住 ~453x1024 这类卡 Paddle 的长图)
OCR_SLOW_CHANNEL_MAX_LONG = int(os.environ.get("OCR_SLOW_CHANNEL_MAX_LONG", "900"))

# SiliconFlow(Paddle)主路提示词:专用 OCR 模型对 verbose 中文提示会陷入"指令回声/重复循环",
# 必须用原生短指令。实测 "Free OCR." 可消除循环并显著提速。
SILICONFLOW_OCR_PROMPT = os.environ.get("SILICONFLOW_OCR_PROMPT", "Free OCR.")
PROMPT_VERSION_SILICONFLOW = "sf-freeocr-v1"
PROMPT_VERSION_MINIMAX = "mm-verbose-v1"

# 终态"无文字"哨兵:区别于 None(瞬时失败需重试)。worker 见到它=该图确实无字,
# 从队列移除、不再重试、不入正文,避免无字图无限消耗 MiniMax 额度。
NO_TEXT = "\x00__OCR_NO_TEXT__\x00"
_LONG_SPLIT_TRUNCATED = "\x00__OCR_LONG_SPLIT_TRUNCATED__\x00"
_OCR_RETRY_LATER = "\x00__OCR_RETRY_LATER__\x00"
# Paddle 返回空时是否再让 MiniMax 给二次意见(默认 是:防 Paddle 误判,且只调一次后即终态)
OCR_PRIMARY_EMPTY_FALLBACK = os.environ.get("OCR_PRIMARY_EMPTY_FALLBACK", "1") not in ("0", "false", "False", "")


class _LongSplitRetryLater(Exception):
    def __init__(self, segment_index):
        super().__init__(segment_index)
        self.segment_index = segment_index

_minimax_api_key = None
_siliconflow_api_key = None
_env_files_loaded = False
_provider_state_lock = threading.Lock()
_minimax_disabled_reason = None
_minimax_pause_until_ts = 0.0
_minimax_pause_reason = None
# SiliconFlow 轻量熔断状态
_siliconflow_pause_until_ts = 0.0
_siliconflow_pause_reason = None
_MINIMAX_QUOTA_STATE_FILE = STATE_DIR / "minimax_ocr_quota_state.json"
_SILICONFLOW_PAUSE_STATE_FILE = STATE_DIR / "siliconflow_ocr_pause_state.json"
_SILICONFLOW_BREAKER_STATE_FILE = STATE_DIR / "siliconflow_ocr_breaker_state.json"
_MINIMAX_KEY_ENV_NAMES = (
    "MINIMAX_API_KEY",
    "MiniMax_API_KEY",
)

_SILICONFLOW_KEY_ENV_NAMES = (
    "SILICONFLOW_API_KEY",
    "SiliconFlow_API_KEY",
)

_ENV_FILE_NAMES = (
    ".env.local",
    ".env.production",
    ".env",
)

_ENV_KEYS_TO_IMPORT = {
    "MiniMax_API_KEY",
    "MINIMAX_API_KEY",
    "MINIMAX_OCR_MODEL",
    "SILICONFLOW_API_KEY",
    "SiliconFlow_API_KEY",
    "SILICONFLOW_OCR_MODEL",
    "SILICONFLOW_URL",
    "SILICONFLOW_OCR_PROMPT",
    "OCR_PRIMARY_TIMEOUT_SEC",
    "OCR_MINIMAX_FALLBACK_ENABLED",
    "OCR_PRIMARY_EMPTY_FALLBACK",
    "OCR_PRIMARY_SKIP_BYTES",
    "OCR_PRIMARY_SKIP_DIM",
    "OCR_PRIMARY_SKIP_ASPECT",
    "OCR_PRIMARY_SKIP_ASPECT_MIN_LONG",
    "OCR_LONG_SPLIT_ENABLED",
    "OCR_LONG_SPLIT_ASPECT",
    "OCR_LONG_SPLIT_MIN_LONG",
    "OCR_LONG_SPLIT_SEG_HEIGHT",
    "OCR_LONG_SPLIT_OVERLAP",
    "OCR_LONG_SPLIT_TARGET_WIDTH",
    "OCR_LONG_SPLIT_MAX_SCALE",
    "OCR_LONG_SPLIT_MAX_SEGMENTS",
    "OCR_LONG_SPLIT_MIN_SUB_HEIGHT",
    "OCR_LONG_SPLIT_MAX_DEPTH",
    "OCR_LONG_SPLIT_SUB_OVERLAP",
    "OCR_LONG_JOB_MAX_WORKERS",
    "OCR_PADDLE_SKIP_CHANNELS",
    "OCR_SLOW_CHANNEL_MAX_LONG",
    "OCR_MINIMAX_QUOTA_PROBE_SEC",
    "OCR_MINIMAX_QUOTA_MAX_SEC",
    "OCR_MINIMAX_NET_PAUSE_SEC",
    "OCR_MINIMAX_CONNECT_TIMEOUT",
    "OCR_SF_RPM_LIMIT",
    "OCR_SF_TPM_LIMIT",
    "OCR_SF_TOKEN_RESERVE",
    "OCR_SF_RATE_MAX_WAIT",
    "OCR_WATERMARK_PROBE_TIMEOUT_SEC",
    "OCR_PADDLE_SHORT_MAX_TOKENS",
}

DEFAULT_WATERMARK_KEYWORDS = (
    "加小植物微信",
    "大小植物微信",
    "小植物微信",
    "植物微信",
    "小植物",
    "小植",
    "植物",
    "防断更",
    "prp7878",
    "prp78",
    "id:100079",
    "100079",
    "id:100189",
    "100189",
    "红色水印",
)
_watermark_keywords = None
OCR_WATERMARK_PROBE_TIMEOUT_SEC = int(os.environ.get("OCR_WATERMARK_PROBE_TIMEOUT_SEC", "60"))

# 这些路由调参在 import 时用默认值;真正生效前(首次 OCR)再用 .env.local 覆盖一次。
# 原因:build_env()/msgflowtrading.py 都不把 .env.local 注入进程环境,.env.local 只靠
# _load_env_files_once() 懒加载,晚于模块级常量求值。
_tunables_loaded = False


def _load_runtime_tunables():
    global _tunables_loaded
    global OCR_PRIMARY_TIMEOUT_SEC, OCR_PRIMARY_EMPTY_FALLBACK, OCR_MINIMAX_FALLBACK_ENABLED
    global OCR_PRIMARY_SKIP_BYTES, OCR_PRIMARY_SKIP_DIM
    global OCR_PRIMARY_SKIP_ASPECT, OCR_PRIMARY_SKIP_ASPECT_MIN_LONG
    global OCR_LONG_SPLIT_ENABLED, OCR_LONG_SPLIT_ASPECT, OCR_LONG_SPLIT_MIN_LONG
    global OCR_LONG_SPLIT_SEG_HEIGHT, OCR_LONG_SPLIT_OVERLAP, OCR_LONG_SPLIT_TARGET_WIDTH
    global OCR_LONG_SPLIT_MAX_SCALE, OCR_LONG_SPLIT_MAX_SEGMENTS
    global OCR_LONG_SPLIT_MIN_SUB_HEIGHT, OCR_LONG_SPLIT_MAX_DEPTH, OCR_LONG_SPLIT_SUB_OVERLAP
    global OCR_LONG_JOB_MAX_WORKERS
    global OCR_PADDLE_SKIP_CHANNELS, SILICONFLOW_OCR_PROMPT, OCR_SLOW_CHANNEL_MAX_LONG
    global OCR_MINIMAX_QUOTA_PROBE_SEC, OCR_MINIMAX_QUOTA_MAX_SEC
    global OCR_MINIMAX_NET_PAUSE_SEC, OCR_MINIMAX_CONNECT_TIMEOUT
    global OCR_WATERMARK_PROBE_TIMEOUT_SEC
    global OCR_SF_RPM_LIMIT, OCR_SF_TPM_LIMIT, OCR_SF_TOKEN_RESERVE, OCR_SF_RATE_MAX_WAIT
    global OCR_PADDLE_SHORT_MAX_TOKENS
    if _tunables_loaded:
        return
    _load_env_files_once()
    _tunables_loaded = True

    def _i(name, cur):
        try:
            return int(os.environ.get(name, cur))
        except Exception:
            return cur

    def _f(name, cur):
        try:
            return float(os.environ.get(name, cur))
        except Exception:
            return cur

    OCR_PRIMARY_TIMEOUT_SEC = _i("OCR_PRIMARY_TIMEOUT_SEC", OCR_PRIMARY_TIMEOUT_SEC)
    OCR_MINIMAX_FALLBACK_ENABLED = os.environ.get(
        "OCR_MINIMAX_FALLBACK_ENABLED",
        "1" if OCR_MINIMAX_FALLBACK_ENABLED else "0",
    ) not in ("0", "false", "False", "")
    OCR_PRIMARY_SKIP_BYTES = _i("OCR_PRIMARY_SKIP_BYTES", OCR_PRIMARY_SKIP_BYTES)
    OCR_PRIMARY_SKIP_DIM = _i("OCR_PRIMARY_SKIP_DIM", OCR_PRIMARY_SKIP_DIM)
    OCR_PRIMARY_SKIP_ASPECT = _f("OCR_PRIMARY_SKIP_ASPECT", OCR_PRIMARY_SKIP_ASPECT)
    OCR_PRIMARY_SKIP_ASPECT_MIN_LONG = _i("OCR_PRIMARY_SKIP_ASPECT_MIN_LONG", OCR_PRIMARY_SKIP_ASPECT_MIN_LONG)
    OCR_LONG_SPLIT_ENABLED = os.environ.get(
        "OCR_LONG_SPLIT_ENABLED", "1" if OCR_LONG_SPLIT_ENABLED else "0"
    ) not in ("0", "false", "False", "")
    OCR_LONG_SPLIT_ASPECT = _f("OCR_LONG_SPLIT_ASPECT", OCR_LONG_SPLIT_ASPECT)
    OCR_LONG_SPLIT_MIN_LONG = _i("OCR_LONG_SPLIT_MIN_LONG", OCR_LONG_SPLIT_MIN_LONG)
    OCR_LONG_SPLIT_SEG_HEIGHT = _i("OCR_LONG_SPLIT_SEG_HEIGHT", OCR_LONG_SPLIT_SEG_HEIGHT)
    OCR_LONG_SPLIT_OVERLAP = _i("OCR_LONG_SPLIT_OVERLAP", OCR_LONG_SPLIT_OVERLAP)
    OCR_LONG_SPLIT_TARGET_WIDTH = _i("OCR_LONG_SPLIT_TARGET_WIDTH", OCR_LONG_SPLIT_TARGET_WIDTH)
    OCR_LONG_SPLIT_MAX_SCALE = _f("OCR_LONG_SPLIT_MAX_SCALE", OCR_LONG_SPLIT_MAX_SCALE)
    OCR_LONG_SPLIT_MAX_SEGMENTS = _i("OCR_LONG_SPLIT_MAX_SEGMENTS", OCR_LONG_SPLIT_MAX_SEGMENTS)
    OCR_LONG_SPLIT_MIN_SUB_HEIGHT = _i("OCR_LONG_SPLIT_MIN_SUB_HEIGHT", OCR_LONG_SPLIT_MIN_SUB_HEIGHT)
    OCR_LONG_SPLIT_MAX_DEPTH = _i("OCR_LONG_SPLIT_MAX_DEPTH", OCR_LONG_SPLIT_MAX_DEPTH)
    OCR_LONG_SPLIT_SUB_OVERLAP = _i("OCR_LONG_SPLIT_SUB_OVERLAP", OCR_LONG_SPLIT_SUB_OVERLAP)
    OCR_LONG_JOB_MAX_WORKERS = max(1, _i("OCR_LONG_JOB_MAX_WORKERS", OCR_LONG_JOB_MAX_WORKERS))
    OCR_MINIMAX_QUOTA_PROBE_SEC = _i("OCR_MINIMAX_QUOTA_PROBE_SEC", OCR_MINIMAX_QUOTA_PROBE_SEC)
    OCR_MINIMAX_QUOTA_MAX_SEC = _i("OCR_MINIMAX_QUOTA_MAX_SEC", OCR_MINIMAX_QUOTA_MAX_SEC)
    OCR_SLOW_CHANNEL_MAX_LONG = _i("OCR_SLOW_CHANNEL_MAX_LONG", OCR_SLOW_CHANNEL_MAX_LONG)
    OCR_MINIMAX_NET_PAUSE_SEC = _i("OCR_MINIMAX_NET_PAUSE_SEC", OCR_MINIMAX_NET_PAUSE_SEC)
    OCR_MINIMAX_CONNECT_TIMEOUT = _i("OCR_MINIMAX_CONNECT_TIMEOUT", OCR_MINIMAX_CONNECT_TIMEOUT)
    OCR_WATERMARK_PROBE_TIMEOUT_SEC = _i("OCR_WATERMARK_PROBE_TIMEOUT_SEC", OCR_WATERMARK_PROBE_TIMEOUT_SEC)
    OCR_SF_RPM_LIMIT = _i("OCR_SF_RPM_LIMIT", OCR_SF_RPM_LIMIT)
    OCR_SF_TPM_LIMIT = _i("OCR_SF_TPM_LIMIT", OCR_SF_TPM_LIMIT)
    OCR_SF_TOKEN_RESERVE = _i("OCR_SF_TOKEN_RESERVE", OCR_SF_TOKEN_RESERVE)
    OCR_SF_RATE_MAX_WAIT = _i("OCR_SF_RATE_MAX_WAIT", OCR_SF_RATE_MAX_WAIT)
    OCR_PADDLE_SHORT_MAX_TOKENS = _i("OCR_PADDLE_SHORT_MAX_TOKENS", OCR_PADDLE_SHORT_MAX_TOKENS)
    _sync_long_job_scheduler()
    SILICONFLOW_OCR_PROMPT = os.environ.get("SILICONFLOW_OCR_PROMPT", SILICONFLOW_OCR_PROMPT) or SILICONFLOW_OCR_PROMPT
    OCR_PRIMARY_EMPTY_FALLBACK = os.environ.get("OCR_PRIMARY_EMPTY_FALLBACK",
                                               "1" if OCR_PRIMARY_EMPTY_FALLBACK else "0") not in ("0", "false", "False", "")
    chans = os.environ.get("OCR_PADDLE_SKIP_CHANNELS", "")
    if chans:
        OCR_PADDLE_SKIP_CHANNELS = {s.strip() for s in chans.split(",") if s.strip()}


def _candidate_env_paths():
    paths = []
    for root in (BASE_DIR, BASE_DIR.parent / "msgFlowWeb"):
        for name in _ENV_FILE_NAMES:
            paths.append(root / name)
    return paths


def _load_watermark_keywords():
    global _watermark_keywords
    if _watermark_keywords is not None:
        return _watermark_keywords
    keywords = list(DEFAULT_WATERMARK_KEYWORDS)
    cfg_path = BASE_DIR / "sync_config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        filter_blocks = []
        if isinstance(cfg, dict):
            for block_key in ("filters", "global_filters"):
                block = cfg.get(block_key)
                if isinstance(block, dict):
                    filter_blocks.append(block)
        for filters in filter_blocks:
            for key in ("watermark_keywords", "keywords"):
                values = filters.get(key)
                if isinstance(values, list):
                    keywords.extend(str(v) for v in values if v)
    except Exception:
        pass
    seen = set()
    result = []
    for kw in keywords:
        normalized = _wm.normalize_keyword_text(kw) if _wm is not None and hasattr(_wm, "normalize_keyword_text") else str(kw)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(str(kw))
    _watermark_keywords = result
    return result


def _parse_env_line(line: str):
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    if stripped.startswith("export "):
        stripped = stripped[len("export "):].lstrip()
    key, value = stripped.split("=", 1)
    key = key.strip()
    value = value.strip()
    if not key:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return key, value


def _load_env_files_once():
    global _env_files_loaded
    if _env_files_loaded:
        return
    _env_files_loaded = True

    loaded = []
    imported_from_file = set()
    for path in _candidate_env_paths():
        if not path.exists():
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                imported = []
                for line in f:
                    parsed = _parse_env_line(line)
                    if not parsed:
                        continue
                    key, value = parsed
                    if key in _ENV_KEYS_TO_IMPORT and value and key not in imported_from_file:
                        os.environ[key] = value
                        imported_from_file.add(key)
                        imported.append(key)
                if imported:
                    loaded.append(f"{path.name}:{','.join(imported)}")
        except Exception as exc:
            print(f"[OCR] env file load skipped {path}: {exc}", file=sys.stderr)

    if loaded:
        print(f"[OCR] env keys loaded from files: {'; '.join(loaded)}", file=sys.stderr)


def _candidate_config_paths():
    seen = []
    custom = os.environ.get("OPENCLAW_CONFIG")
    if custom:
        seen.append(Path(custom))
    seen.append(Path(r"C:\Users\Administrator\.lark-cli\openclaw\config.json"))
    seen.append(Path(r"C:\Users\Administrator\.openclaw\openclaw.json"))
    seen.append(Path(r"C:\Users\Administrator\.openclaw\config.json"))
    seen.append(BASE_DIR / "openclaw.json")
    return seen


def _read_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _read_minimax_key_from_config(path: Path) -> str:
    cfg = _read_json(path)
    return (
        cfg.get("models", {}).get("providers", {}).get("minimax", {}).get("apiKey", "")
        or cfg.get("models", {}).get("providers", {}).get("minimax", {}).get("api_key", "")
        or cfg.get("apiKey", "")
        or cfg.get("api_key", "")
    )


def _read_key_from_env(names):
    _load_env_files_once()
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return name, value
    return None, ""


def _has_minimax_key_source() -> bool:
    _load_env_files_once()
    _, env_value = _read_key_from_env(_MINIMAX_KEY_ENV_NAMES)
    if env_value:
        return True
    for path in _candidate_config_paths():
        if not path.exists():
            continue
        try:
            if _read_minimax_key_from_config(path).strip():
                return True
        except Exception:
            continue
    return False


def _get_minimax_api_key():
    global _minimax_api_key
    if _minimax_api_key is not None:
        return _minimax_api_key

    env_name, value = _read_key_from_env(_MINIMAX_KEY_ENV_NAMES)
    if value:
        _minimax_api_key = value
        print(f"[OCR] MiniMax key loaded from env {env_name} (len={len(value)})", file=sys.stderr)
        return _minimax_api_key

    errors = []
    for path in _candidate_config_paths():
        if not path.exists():
            continue
        try:
            key = _read_minimax_key_from_config(path).strip()
            if key:
                _minimax_api_key = key
                print(f"[OCR] MiniMax key loaded from {path} (len={len(key)})", file=sys.stderr)
                return _minimax_api_key
        except Exception as exc:
            errors.append(f"{path}: {exc}")

    raise RuntimeError(
        "Unable to load MiniMax API key. Set MINIMAX_API_KEY "
        "or point OPENCLAW_CONFIG to a config file with the key. "
        f"Tried: {errors}"
    )


def _get_minimax_ocr_model():
    _load_env_files_once()
    return os.environ.get("MINIMAX_OCR_MODEL", DEFAULT_MINIMAX_OCR_MODEL).strip() or DEFAULT_MINIMAX_OCR_MODEL


def _has_siliconflow_key_source() -> bool:
    _load_env_files_once()
    _, value = _read_key_from_env(_SILICONFLOW_KEY_ENV_NAMES)
    return bool(value)


def _get_siliconflow_api_key():
    global _siliconflow_api_key
    if _siliconflow_api_key is not None:
        return _siliconflow_api_key
    env_name, value = _read_key_from_env(_SILICONFLOW_KEY_ENV_NAMES)
    if value:
        _siliconflow_api_key = value
        print(f"[OCR] SiliconFlow key loaded from env {env_name} (len={len(value)})", file=sys.stderr)
        return _siliconflow_api_key
    raise RuntimeError("Unable to load SiliconFlow API key. Set SILICONFLOW_API_KEY.")


def _get_siliconflow_ocr_model():
    _load_env_files_once()
    return os.environ.get("SILICONFLOW_OCR_MODEL", DEFAULT_SILICONFLOW_OCR_MODEL).strip() or DEFAULT_SILICONFLOW_OCR_MODEL


_STOCK_TABLE_HEADERS = ("代码", "名称", "涨幅", "现价", "总金额")
_STOCK_TABLE_AMOUNT_HEADERS = {"总金额", "总市值", "总盈额", "成交额"}


def _is_stock_pct_cell(value):
    return bool(re.fullmatch(r"[+-]?\d+(?:\.\d+)?%", str(value or "").strip()))


def _looks_like_stock_price_cell(value):
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", str(value or "").strip()))


def _looks_like_stock_amount_cell(value):
    return bool(re.fullmatch(r"\d+(?:\.\d+)?(?:万|亿)", str(value or "").strip()))


def _looks_like_stock_code_cell(value):
    return bool(re.fullmatch(r"\d{5,8}", str(value or "").strip()))


def _extract_vertical_stock_rows(cells):
    rows = []
    idx = 0
    while idx + 4 < len(cells):
        code, name, pct, price, amount = cells[idx:idx + 5]
        if not (
            _looks_like_stock_code_cell(code)
            and bool(str(name or "").strip())
            and _is_stock_pct_cell(pct)
            and _looks_like_stock_price_cell(price)
            and _looks_like_stock_amount_cell(amount)
        ):
            break
        rows.append(f"{code} {name} {pct} {price} {amount}")
        idx += 5
    return rows, idx


def _normalize_vertical_stock_table(lines):
    """Repair OCR that emits a stock table column-by-column instead of row-by-row."""
    if len(lines) < 16:
        return lines

    header_idx = None
    amount_header = None
    for i in range(0, len(lines) - 4):
        window = tuple(lines[i:i + 5])
        if (window[0], window[1], window[2], window[3]) == _STOCK_TABLE_HEADERS[:4] and window[4] in _STOCK_TABLE_AMOUNT_HEADERS:
            header_idx = i
            amount_header = window[4]
            break
    if header_idx is None:
        for i in range(0, len(lines) - 15):
            if lines[i] != "代码":
                continue
            cells = lines[i + 1:]
            rows, idx = _extract_vertical_stock_rows(cells)
            if len(rows) < 3:
                continue
            prefix = [
                line for line in lines[:i]
                if not re.fullmatch(r"\d{1,3}", line)
            ]
            return prefix + ["代码 名称 涨幅 现价 总金额"] + rows + cells[idx:]
        return lines

    cells = lines[header_idx + 5:]
    rows, idx = _extract_vertical_stock_rows(cells)
    if len(rows) < 3:
        return lines

    prefix = [
        line for line in lines[:header_idx]
        if not re.fullmatch(r"\d{1,3}", line)
    ]
    return prefix + [f"代码 名称 涨幅 现价 {amount_header}"] + rows + cells[idx:]


def _clean_ocr_text(text):
    if not text:
        return text
    noise = [
        "以下是提取自图片中的文字内容，按其在页面中的位置和段落格式整理：",
        "以下是提取自图片中的文字内容，并尽量保持了原有的排版格式：",
        "根据您的要求，以下是提取自图片中的文字内容，并尽量保持了原有的排版格式：",
        "图片中的文字内容如下：",
        "这张图片中的文字内容如下：",
        "以下是图片中的文字内容：",
        "加微信：",
        "加微信",
        "加科植物微信：",
        "加科植物微信:",
        "红色水印：",
        "黑色正文：",
        "水印文字：",
        "加植物微信：",
        "加植物微信",
        "prp7878",
    ]
    for item in noise:
        text = text.replace(item, "")
    lines = [line.strip() for line in text.split("\n")]
    lines = [line for line in lines if line]
    lines = _normalize_vertical_stock_table(lines)
    return _collapse_repeated_lines("\n".join(lines).strip())


def _parse_minimax_response(response_json):
    # OpenAI-style response: choices[0].message.content
    choices = response_json.get("choices", [])
    if choices:
        content = choices[0].get("message", {}).get("content", "")
        if content:
            return content.strip()
    # Fallback: legacy MiniMax format with base_resp
    base_resp = response_json.get("base_resp")
    if isinstance(base_resp, dict) and "status_code" in base_resp:
        status_code = base_resp.get("status_code")
        if str(status_code) != "0":
            status_msg = base_resp.get("status_msg") or "unknown"
            raise RuntimeError(f"primary business status {status_code}: {status_msg}")
    return (response_json.get("content") or "").strip()


def _disable_minimax(reason):
    global _minimax_disabled_reason
    with _provider_state_lock:
        if _minimax_disabled_reason is None:
            _minimax_disabled_reason = reason


def _is_minimax_disabled():
    return _minimax_disabled_reason is not None


def _is_invalid_minimax_key_error(exc):
    msg = str(exc).lower()
    return "invalid api key" in msg or "business status 2049" in msg


def _is_minimax_quota_error(exc):
    """Detect MiniMax errors that should trigger a global OCR pause.

    - 2056: Token Plan usage cap (server tells us when quota resets)
    - 1033: Transient "system error" — gateway/load-balancer upstream issue;
      hammer-retry makes it worse, so treat like a quota cooldown.
    """
    msg = str(exc).lower()
    return (
        "usage limit exceeded" in msg
        or "business status 2056" in msg
        or "business status 1033" in msg
    )


def _is_minimax_sensitive_error(exc):
    """1026 input image sensitive:内容被判敏感、永久拒绝,重试无用 → 应终态丢弃。"""
    msg = str(exc).lower()
    return "business status 1026" in msg or "sensitive" in msg


# MiniMax 额度按 5h 滚动窗口 + 日切恢复。我们不盲目暂停满 5h,而是按 reset 时间或
# 周期性探测;并把暂停时长夹到"下一个日切"以内,保证日切后立即重试。
OCR_MINIMAX_QUOTA_PROBE_SEC = int(os.environ.get("OCR_MINIMAX_QUOTA_PROBE_SEC", "900"))   # 默认 15min 探测
OCR_MINIMAX_QUOTA_MAX_SEC = int(os.environ.get("OCR_MINIMAX_QUOTA_MAX_SEC", str(5 * 3600)))  # 5h 封顶
# MiniMax 网络错误(连不上/超时)也触发熔断:短暂暂停,避免反复 90s 硬刚把 worker 槽位占死。
OCR_MINIMAX_NET_PAUSE_SEC = int(os.environ.get("OCR_MINIMAX_NET_PAUSE_SEC", "60"))
# 连接超时单独设短(读超时仍用 OCR_TIMEOUT_SEC),网络不通时快速失败、快点触发熔断。
OCR_MINIMAX_CONNECT_TIMEOUT = int(os.environ.get("OCR_MINIMAX_CONNECT_TIMEOUT", "8"))


def _is_minimax_network_error(exc):
    """MiniMax 连接/超时类错误(网络抽风),应触发短暂熔断、别 90s 硬刚。"""
    msg = str(exc).lower()
    return any(k in msg for k in (
        "timeout", "timed out", "connection", "connectionpool", "max retries",
        "temporarily", "name resolution", "reset by peer", "read timed out",
    ))


def _seconds_to_next_local_midnight():
    now = datetime.datetime.now()
    nxt = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((nxt - now).total_seconds())


def _quota_pause_seconds(reason):
    """计算 MiniMax 额度暂停秒数。

    优先用错误里带的 reset 时间;否则用周期探测间隔。
    统一夹到 [60, min(5h, 到下一个日切的时间 + 60)]——日切会恢复额度,所以暂停不跨日切。
    """
    msg = str(reason)
    daily_cap = _seconds_to_next_local_midnight() + 60   # 跨过日切一点点即重试
    hard_cap = min(OCR_MINIMAX_QUOTA_MAX_SEC, daily_cap)

    parsed = None
    iso_match = re.search(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)?)", msg)
    if iso_match:
        try:
            iso_text = iso_match.group(1).replace("Z", "+00:00")
            target = datetime.datetime.fromisoformat(iso_text)
            now = datetime.datetime.now(target.tzinfo) if target.tzinfo else datetime.datetime.now()
            if target > now:
                parsed = int((target - now).total_seconds()) + 30
        except Exception:
            parsed = None
    if parsed is None:
        minute_match = re.search(r"reset[^0-9]*(\d{1,2}):(\d{2})", msg, re.IGNORECASE)
        if minute_match:
            now = datetime.datetime.now()
            target = now.replace(hour=int(minute_match.group(1)), minute=int(minute_match.group(2)),
                                 second=0, microsecond=0)
            if target <= now:
                target += datetime.timedelta(days=1)
            parsed = int((target - now).total_seconds()) + 30

    secs = parsed if parsed is not None else OCR_MINIMAX_QUOTA_PROBE_SEC
    return max(60, min(hard_cap, secs))


# ---- SiliconFlow(Paddle)轻量熔断:连续上游 5xx/429 后短暂暂停,避免硬刚 ----
OCR_SILICONFLOW_PAUSE_SEC = int(os.environ.get("OCR_SILICONFLOW_PAUSE_SEC", "120"))
OCR_SILICONFLOW_BREAKER_THRESHOLD = int(os.environ.get("OCR_SILICONFLOW_BREAKER_THRESHOLD", "3"))
OCR_SILICONFLOW_BREAKER_WINDOW_SEC = int(os.environ.get("OCR_SILICONFLOW_BREAKER_WINDOW_SEC", "30"))


def _read_siliconflow_breaker_state():
    try:
        data = json.loads(_SILICONFLOW_BREAKER_STATE_FILE.read_text(encoding="utf-8-sig"))
        return int(data.get("count") or 0), float(data.get("lastErrorTs") or 0), data.get("reason")
    except Exception:
        return 0, 0.0, None


def _write_siliconflow_breaker_state(count, last_error_ts, reason):
    tmp = _SILICONFLOW_BREAKER_STATE_FILE.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps({
            "count": int(count or 0),
            "lastErrorTs": float(last_error_ts or 0),
            "lastErrorIso": datetime.datetime.fromtimestamp(last_error_ts).isoformat() if last_error_ts else None,
            "reason": str(reason) if reason else None,
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_SILICONFLOW_BREAKER_STATE_FILE)
    except Exception:
        pass


def _reset_siliconflow_breaker():
    try:
        if _SILICONFLOW_BREAKER_STATE_FILE.exists():
            _SILICONFLOW_BREAKER_STATE_FILE.unlink()
    except Exception:
        pass


def _register_siliconflow_breaker_error(reason):
    now = _time.time()
    with _provider_state_lock:
        count, last_error_ts, _ = _read_siliconflow_breaker_state()
        if (now - last_error_ts) > OCR_SILICONFLOW_BREAKER_WINDOW_SEC:
            count = 0
        count += 1
        _write_siliconflow_breaker_state(count, now, reason)
        should_pause = count >= max(1, OCR_SILICONFLOW_BREAKER_THRESHOLD)
        if should_pause:
            _reset_siliconflow_breaker()
    if should_pause:
        _pause_siliconflow(reason)
        return True, count
    return False, count


def _read_siliconflow_pause_state():
    try:
        data = json.loads(_SILICONFLOW_PAUSE_STATE_FILE.read_text(encoding="utf-8-sig"))
        return float(data.get("pauseUntilTs") or 0), data.get("reason")
    except Exception:
        return 0.0, None


def _write_siliconflow_pause_state(until_ts, reason):
    tmp = _SILICONFLOW_PAUSE_STATE_FILE.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps({
            "pauseUntilTs": until_ts,
            "pauseUntilIso": datetime.datetime.fromtimestamp(until_ts).isoformat(),
            "reason": str(reason),
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_SILICONFLOW_PAUSE_STATE_FILE)
    except Exception:
        pass


def _pause_siliconflow(reason, pause_sec=None):
    global _siliconflow_pause_until_ts, _siliconflow_pause_reason
    pause_sec = pause_sec or OCR_SILICONFLOW_PAUSE_SEC
    with _provider_state_lock:
        until = _time.time() + pause_sec
        if until > _siliconflow_pause_until_ts:
            _siliconflow_pause_until_ts = until
            _siliconflow_pause_reason = str(reason)
            _write_siliconflow_pause_state(until, reason)
    return pause_sec


def _siliconflow_pause_remaining():
    with _provider_state_lock:
        file_until, file_reason = _read_siliconflow_pause_state()
        if file_until > _siliconflow_pause_until_ts:
            until, reason = file_until, file_reason
        else:
            until, reason = _siliconflow_pause_until_ts, _siliconflow_pause_reason
        return max(0, int(until - _time.time())), reason


def _is_siliconflow_breaker_error(exc):
    msg = str(exc).lower()
    return ("http 429" in msg or "http 5" in msg or "too many requests" in msg
            or "service unavailable" in msg or "bad gateway" in msg)


def _read_minimax_quota_state():
    try:
        data = json.loads(_MINIMAX_QUOTA_STATE_FILE.read_text(encoding="utf-8-sig"))
        until = float(data.get("pauseUntilTs") or 0)
        reason = data.get("reason")
        return until, reason
    except Exception:
        return 0.0, None


def _write_minimax_quota_state(until_ts, reason):
    tmp = _MINIMAX_QUOTA_STATE_FILE.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps({
            "pauseUntilTs": until_ts,
            "pauseUntilIso": datetime.datetime.fromtimestamp(until_ts).isoformat(),
            "reason": str(reason),
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_MINIMAX_QUOTA_STATE_FILE)
    except Exception as exc:
        _llm_log(f"MiniMax quota state save failed: {exc}", "WARN")


def _pause_minimax_for_quota(reason, pause_sec=None):
    global _minimax_pause_until_ts, _minimax_pause_reason
    if pause_sec is None:
        pause_sec = _quota_pause_seconds(reason)
    with _provider_state_lock:
        until = _time.time() + pause_sec
        if until > _minimax_pause_until_ts:
            _minimax_pause_until_ts = until
            _minimax_pause_reason = str(reason)
            _write_minimax_quota_state(until, reason)
    return pause_sec


def _minimax_quota_pause_remaining():
    with _provider_state_lock:
        file_until, file_reason = _read_minimax_quota_state()
        if file_until > _minimax_pause_until_ts:
            until = file_until
            reason = file_reason
        else:
            until = _minimax_pause_until_ts
            reason = _minimax_pause_reason
        remaining = int(until - _time.time())
    return max(0, remaining), reason


OCR_PROMPT = (
    "严格执行以下要求："
    "1.只输出图片中可见的原始文字，一字不改，不做任何润色；"
    "2.必须保留图片中所有的可见内容，包括回复头（如『回复 @xxx：』）、"
    "分隔线（如 ---、===、连续 5 个及以上 - 或 =）、空行、换行结构；"
    "3.不添加任何前缀说明；"
    "4.不翻译、不解释、不总结；"
    "5.忽略所有红色/黑色水印文字、二维码提示、引流微信号等明显非正文噪声；"
    "6.若图片中无文字则输出空字符串。"
)


def _prepare_minimax_m3_image_b64(b64_data, msg_tag):
    model = _get_minimax_ocr_model()
    if model != "MiniMax-M3":
        return b64_data
    temp_path = STATE_DIR / f"minimax_m3_{threading.get_ident()}_{os.getpid()}.png"
    try:
        raw = base64.b64decode(b64_data, validate=False)
        temp_path.write_bytes(raw)
        size_bytes, width, height = _image_meta(b64_data)
        long_side = max(width, height)
        if long_side <= OCR_PRIMARY_SKIP_DIM:
            return b64_data
        before = temp_path.stat().st_size if temp_path.exists() else 0
        _compress_image(temp_path, str(msg_tag))
        after = temp_path.stat().st_size if temp_path.exists() else before
        if after and after < before:
            _ocr_log(f"{msg_tag} MiniMax-M3 precompress {before//1024}KB -> {after//1024}KB because long_side={long_side}>{OCR_PRIMARY_SKIP_DIM}", task_tid=None)
        return base64.b64encode(temp_path.read_bytes()).decode("ascii")
    except Exception as exc:
        _ocr_log(f"{msg_tag} MiniMax-M3 precompress skipped: {type(exc).__name__}: {exc}", "WARN", task_tid=None)
        return b64_data
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except Exception:
            pass


def _should_split_long_image(width, height, ctx):
    if not OCR_LONG_SPLIT_ENABLED or ctx.get("long_split_segment"):
        return False
    return _is_extreme_long_image(
        width,
        height,
        aspect=OCR_LONG_SPLIT_ASPECT,
        min_long=OCR_LONG_SPLIT_MIN_LONG,
    )


def _is_long_job_batch_item(image_path_or_base64, ctx):
    if not OCR_LONG_SPLIT_ENABLED or (ctx or {}).get("long_split_segment"):
        return False
    try:
        b64_data = _resolve_b64(image_path_or_base64)
        _size_bytes, width, height = _image_meta(b64_data)
        return _should_split_long_image(width, height, ctx or {})
    except Exception:
        return False


def _run_with_long_job_slot(fn, msg_tag, task_tid):
    started = _time.perf_counter()
    _long_image_job_semaphore.acquire()
    waited_ms = int((_time.perf_counter() - started) * 1000)
    try:
        if waited_ms >= 500:
            _ocr_log(f"{msg_tag} long image job waited {waited_ms}ms for slot", task_tid=task_tid)
        return fn()
    finally:
        _long_image_job_semaphore.release()


def _encode_long_segment_b64(image, box, scale):
    try:
        import cv2
    except Exception:
        return None, None
    left, top, right, bottom = box
    crop = image[top:bottom, left:right]
    if crop.size == 0:
        return None, None
    if scale > 1.01:
        new_size = (max(1, int(crop.shape[1] * scale)), max(1, int(crop.shape[0] * scale)))
        crop = cv2.resize(crop, new_size, interpolation=cv2.INTER_CUBIC)
    ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ok:
        return None, None
    raw = buf.tobytes()
    return base64.b64encode(raw).decode("ascii"), (crop.shape[1], crop.shape[0], len(raw))


def _decode_long_image(b64_data):
    try:
        import cv2
        import numpy as np
    except Exception as exc:
        raise RuntimeError(f"OpenCV unavailable for long split: {exc}") from exc
    raw = base64.b64decode(b64_data, validate=False)
    arr = np.frombuffer(raw, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("OpenCV failed to decode image for long split")
    return image


def _iter_long_image_segments(b64_data):
    image = _decode_long_image(b64_data)
    h, w = image.shape[:2]
    vertical = h >= w
    long_side = h if vertical else w
    short_side = w if vertical else h
    seg_len = max(400, min(OCR_LONG_SPLIT_SEG_HEIGHT, long_side))
    overlap = max(0, min(OCR_LONG_SPLIT_OVERLAP, seg_len // 3))
    step = max(1, seg_len - overlap)
    scale = min(OCR_LONG_SPLIT_MAX_SCALE, max(1.0, OCR_LONG_SPLIT_TARGET_WIDTH / max(1, short_side)))
    segments = []
    start = 0
    idx = 0
    while start < long_side and idx < OCR_LONG_SPLIT_MAX_SEGMENTS:
        end = min(long_side, start + seg_len)
        if vertical:
            box = (0, start, w, end)
        else:
            box = (start, 0, end, h)
        seg_b64, meta = _encode_long_segment_b64(image, box, scale)
        if seg_b64:
            segments.append((seg_b64, box, meta))
        idx += 1
        if end >= long_side:
            break
        start += step
    return segments


def _merge_segment_texts(parts):
    merged = []
    for part in parts:
        text = _clean_ocr_text(part)
        if not text or text == NO_TEXT:
            continue
        if merged:
            prev_text, text = _dedupe_adjacent_segment_boundary(merged[-1], text)
            merged[-1] = prev_text
        if text:
            merged.append(text)
    return _collapse_merged_segment_duplicates(merged)


def _looks_like_open_boundary(text, from_tail=True):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return False
    sample = lines[-1] if from_tail else lines[0]
    if len(_normalize_boundary_compare_text(sample)) < 10:
        return False
    return not sample.endswith(("。", "！", "？", ".", "!", "?", "”", '"', "’", "'", "：", ":"))


def _normalize_boundary_compare_text(text):
    value = unicodedata.normalize("NFKC", (text or "").strip()).lower()
    value = re.sub(r"[\s\u3000]+", "", value)
    value = value.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    value = value.replace("，", ",").replace("。", ".").replace("：", ":").replace("；", ";")
    value = value.replace("！", "!").replace("？", "?").replace("（", "(").replace("）", ")")
    return value


def _boundary_similarity(left, right):
    left_norm = _normalize_boundary_compare_text(left)
    right_norm = _normalize_boundary_compare_text(right)
    if not left_norm or not right_norm:
        return 0.0
    if left_norm == right_norm:
        return 1.0
    shorter, longer = (left_norm, right_norm) if len(left_norm) <= len(right_norm) else (right_norm, left_norm)
    contains_ratio = (len(shorter) / len(longer)) if shorter and shorter in longer else 0.0
    ratio = difflib.SequenceMatcher(None, left_norm, right_norm).ratio()
    overlap_ratio = 0.0
    max_overlap = min(len(left_norm), len(right_norm), 160)
    min_overlap = min(max_overlap, 24)
    for size in range(max_overlap, 0, -8):
        if size < min_overlap and max_overlap >= 24:
            break
        overlap_ratio = max(
            overlap_ratio,
            difflib.SequenceMatcher(None, left_norm[-size:], right_norm[:size]).ratio(),
        )
        if overlap_ratio >= 0.96:
            break
    return max(ratio, contains_ratio, overlap_ratio)


def _boundary_text_quality(text):
    norm = _normalize_boundary_compare_text(text)
    if not norm:
        return 0
    bonus = 0
    stripped = (text or "").rstrip()
    if stripped.endswith(("。", "！", "？", ".", "!", "?", "”", '"', "’", "'")):
        bonus += 12
    if stripped.startswith(("-", "•", "1.", "2.", "3.")):
        bonus += 4
    return len(norm) + bonus


def _find_boundary_overlap(prev_lines, next_lines):
    best = None
    max_prev = min(4, len(prev_lines))
    max_next = min(4, len(next_lines))
    for prev_count in range(1, max_prev + 1):
        prev_group = "\n".join(prev_lines[-prev_count:]).strip()
        prev_norm = _normalize_boundary_compare_text(prev_group)
        if len(prev_norm) < 4:
            continue
        for next_count in range(1, max_next + 1):
            next_group = "\n".join(next_lines[:next_count]).strip()
            next_norm = _normalize_boundary_compare_text(next_group)
            min_len = min(len(prev_norm), len(next_norm))
            max_len = max(len(prev_norm), len(next_norm))
            if min_len < 4:
                continue
            similarity = _boundary_similarity(prev_group, next_group)
            strong_exact = similarity >= 0.97 and min_len >= 4
            strong_fuzzy = similarity >= 0.90 and min_len >= 18
            fragment_full = similarity >= 0.78 and min_len >= 30 and (max_len - min_len) >= 10
            if not (strong_exact or strong_fuzzy or fragment_full):
                continue
            candidate = {
                "prev_count": prev_count,
                "next_count": next_count,
                "similarity": similarity,
                "min_len": min_len,
                "score": (similarity * 1000) + min_len,
                "prev_text": prev_group,
                "next_text": next_group,
            }
            if best is None or candidate["score"] > best["score"]:
                best = candidate
    return best


def _dedupe_adjacent_segment_boundary(prev_text, next_text):
    prev_clean = (prev_text or "").strip()
    next_clean = (next_text or "").strip()
    if not prev_clean or not next_clean:
        return prev_clean, next_clean
    prev_lines = [line.rstrip() for line in prev_clean.splitlines() if line.strip()]
    next_lines = [line.rstrip() for line in next_clean.splitlines() if line.strip()]
    if not prev_lines or not next_lines:
        return prev_clean, next_clean

    overlap = _find_boundary_overlap(prev_lines, next_lines)
    if not overlap:
        return prev_clean, next_clean

    prev_quality = _boundary_text_quality(overlap["prev_text"])
    next_quality = _boundary_text_quality(overlap["next_text"])
    trim_prev = next_quality >= (prev_quality + 8)
    if trim_prev:
        prev_lines = prev_lines[:-overlap["prev_count"]]
    else:
        next_lines = next_lines[overlap["next_count"]:]

    return "\n".join(prev_lines).strip(), "\n".join(next_lines).strip()


def _combine_boxes(first_box, second_box):
    return (
        min(first_box[0], second_box[0]),
        min(first_box[1], second_box[1]),
        max(first_box[2], second_box[2]),
        max(first_box[3], second_box[3]),
    )


def _should_attempt_boundary_rescue(overlap, prev_text, next_text):
    if not overlap:
        return False
    if overlap["similarity"] >= 0.97 and overlap["min_len"] <= 24:
        return False
    if overlap["similarity"] < 0.90:
        return True
    if _looks_like_open_boundary(prev_text, from_tail=True):
        return True
    if _looks_like_open_boundary(next_text, from_tail=False):
        return True
    prev_quality = _boundary_text_quality(overlap["prev_text"])
    next_quality = _boundary_text_quality(overlap["next_text"])
    return abs(prev_quality - next_quality) >= 10


def _build_boundary_rescue_box(prev_box, next_box):
    prev_w = max(1, prev_box[2] - prev_box[0])
    prev_h = max(1, prev_box[3] - prev_box[1])
    next_w = max(1, next_box[2] - next_box[0])
    next_h = max(1, next_box[3] - next_box[1])
    vertical = max(prev_h, next_h) >= max(prev_w, next_w)
    pad = max(80, OCR_LONG_SPLIT_BOUNDARY_RESCUE_PAD)
    if vertical:
        return (
            min(prev_box[0], next_box[0]),
            max(min(prev_box[1], next_box[1]), next_box[1] - pad),
            max(prev_box[2], next_box[2]),
            min(max(prev_box[3], next_box[3]), prev_box[3] + pad),
        )
    return (
        max(min(prev_box[0], next_box[0]), next_box[0] - pad),
        min(prev_box[1], next_box[1]),
        min(max(prev_box[2], next_box[2]), prev_box[2] + pad),
        max(prev_box[3], next_box[3]),
    )


def _ocr_long_boundary_rescue_text(image, prev_box, next_box, pair_index, message_id, task_tid, ctx, base_event, image_key):
    rescue_box = _build_boundary_rescue_box(prev_box, next_box)
    if rescue_box[2] <= rescue_box[0] or rescue_box[3] <= rescue_box[1]:
        return ""
    _ocr_event(base_event(stage="preprocess", provider="long_split", status="boundary_rescue_start",
                          segment_index=f"boundary{pair_index}", segment_box=list(rescue_box)))
    try:
        parts = _ocr_long_segment_with_retry(
            image,
            rescue_box,
            f"boundary{pair_index}",
            message_id,
            task_tid,
            ctx,
            base_event,
            image_key,
            depth=0,
        )
    except _LongSplitRetryLater:
        return ""
    rescued = _merge_segment_texts(parts)
    if rescued:
        _ocr_event(base_event(stage="preprocess", provider="long_split", status="boundary_rescue_success",
                              segment_index=f"boundary{pair_index}", segment_box=list(rescue_box),
                              output_len=len(rescued), text_preview=rescued[:160]))
    return rescued


def _merge_adjacent_segment_pair(prev_text, next_text, prev_box, next_box, image, pair_index,
                                 message_id, task_tid, ctx, base_event, image_key):
    prev_clean = (prev_text or "").strip()
    next_clean = (next_text or "").strip()
    if not prev_clean or not next_clean:
        return None
    prev_lines = [line.rstrip() for line in prev_clean.splitlines() if line.strip()]
    next_lines = [line.rstrip() for line in next_clean.splitlines() if line.strip()]
    if not prev_lines or not next_lines:
        return None
    overlap = _find_boundary_overlap(prev_lines, next_lines)
    if not overlap:
        return None

    prefix_prev = prev_lines[:-overlap["prev_count"]]
    suffix_next = next_lines[overlap["next_count"]:]
    prev_quality = _boundary_text_quality(overlap["prev_text"])
    next_quality = _boundary_text_quality(overlap["next_text"])
    boundary_text = ""
    rescued = ""
    if _should_attempt_boundary_rescue(overlap, prev_clean, next_clean):
        rescued = _clean_ocr_text(_ocr_long_boundary_rescue_text(
            image, prev_box, next_box, pair_index, message_id, task_tid, ctx, base_event, image_key
        ) or "")
    if rescued:
        rescue_bridge = _merge_segment_texts([
            overlap["prev_text"],
            rescued,
            overlap["next_text"],
        ])
        bridge_lines = [line.rstrip() for line in rescue_bridge.splitlines()]
        combined_lines = list(prefix_prev)
        combined_lines.extend(_prune_nearby_incomplete_lines(bridge_lines))
        combined_lines.extend(line.rstrip() for line in suffix_next if line.strip())
        combined = "\n".join(combined_lines).strip()
        return {
            "text": combined,
            "box": _combine_boxes(prev_box, next_box),
            "overlap": overlap,
            "rescued": True,
        }
    rescued_quality = _boundary_text_quality(rescued)
    if rescued and rescued_quality >= max(prev_quality, next_quality):
        boundary_text = rescued
    elif next_quality >= (prev_quality + 8):
        boundary_text = overlap["next_text"].strip()
    else:
        boundary_text = overlap["prev_text"].strip()

    combined_lines = list(prefix_prev)
    if boundary_text:
        combined_lines.extend(line.rstrip() for line in boundary_text.splitlines() if line.strip())
    combined_lines.extend(line.rstrip() for line in suffix_next if line.strip())
    combined = "\n".join(_prune_nearby_incomplete_lines(combined_lines)).strip()
    return {
        "text": combined,
        "box": _combine_boxes(prev_box, next_box),
        "overlap": overlap,
        "rescued": bool(rescued and boundary_text == rescued),
    }


def _merge_long_segment_outputs(segment_outputs, image, message_id, task_tid, ctx, base_event, image_key):
    if not segment_outputs:
        return ""
    merged_outputs = []
    for output in segment_outputs:
        text = (output.get("text") or "").strip()
        if not text:
            continue
        current = {"text": text, "box": output["box"], "index": output.get("index")}
        if not merged_outputs:
            merged_outputs.append(current)
            continue
        pair = _merge_adjacent_segment_pair(
            merged_outputs[-1]["text"],
            current["text"],
            merged_outputs[-1]["box"],
            current["box"],
            image,
            len(merged_outputs),
            message_id,
            task_tid,
            ctx,
            base_event,
            image_key,
        )
        if pair:
            merged_outputs[-1] = {
                "text": pair["text"],
                "box": pair["box"],
                "index": f"{merged_outputs[-1].get('index')}+{current.get('index')}",
            }
        else:
            merged_outputs.append(current)
    return _collapse_merged_segment_duplicates([item["text"] for item in merged_outputs])


def _collapse_merged_segment_duplicates(parts):
    staged_lines = []
    for part in parts:
        for line in part.splitlines():
            s = line.strip()
            if not s:
                if staged_lines and staged_lines[-1] != "":
                    staged_lines.append("")
                continue
            staged_lines.append(line.rstrip())
        if staged_lines and staged_lines[-1] != "":
            staged_lines.append("")

    merged = []
    seen = set()
    pruned_lines = _prune_nearby_incomplete_lines(staged_lines, lookahead=8)
    pruned_lines = _prune_nearby_redundant_lines(pruned_lines, window=18)
    lines = []
    for line in pruned_lines:
        s = line.strip()
        if not s:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        key = _normalize_boundary_compare_text(s)
        if len(key) >= 8 and key in seen:
            continue
        seen.add(key)
        lines.append(s)
    cleaned = "\n".join(lines).strip()
    if cleaned:
        merged.append(cleaned)
    return "\n\n".join(merged).strip()


def _prune_nearby_incomplete_lines(lines, lookahead=5):
    kept = []
    stripped_lines = [line.rstrip() for line in lines]
    for idx, line in enumerate(stripped_lines):
        text = line.strip()
        if not text:
            if kept and kept[-1] != "":
                kept.append("")
            continue
        if text in ("星", "星环"):
            continue
        drop = False
        current_norm = _normalize_boundary_compare_text(text)
        if current_norm:
            for probe in range(idx + 1, min(len(stripped_lines), idx + lookahead + 1)):
                later = stripped_lines[probe].strip()
                if not later:
                    continue
                later_norm = _normalize_boundary_compare_text(later)
                if not later_norm:
                    continue
                similarity = _boundary_similarity(text, later)
                if similarity < 0.72:
                    continue
                if _boundary_text_quality(later) < (_boundary_text_quality(text) + 8):
                    continue
                if not (_looks_like_open_boundary(text, from_tail=True)
                        or len(later_norm) >= (len(current_norm) + 12)):
                    continue
                drop = True
                break
        if not drop:
            kept.append(text)
    return kept


def _prune_nearby_redundant_lines(lines, window=12):
    kept = []
    stripped_lines = [line.rstrip() for line in lines]
    for idx, line in enumerate(stripped_lines):
        text = line.strip()
        if not text:
            if kept and kept[-1] != "":
                kept.append("")
            continue
        current_norm = _normalize_boundary_compare_text(text)
        if not current_norm:
            continue
        current_quality = _boundary_text_quality(text)
        drop = False
        start = max(0, idx - window)
        end = min(len(stripped_lines), idx + window + 1)
        for probe in range(start, end):
            if probe == idx:
                continue
            other = stripped_lines[probe].strip()
            if not other:
                continue
            other_norm = _normalize_boundary_compare_text(other)
            if not other_norm:
                continue
            other_quality = _boundary_text_quality(other)
            if current_norm == other_norm:
                if probe < idx and other_quality >= current_quality:
                    drop = True
                    break
                continue
            if len(current_norm) >= 8 and current_norm in other_norm:
                if (len(other_norm) - len(current_norm)) >= 8 and other_quality >= current_quality:
                    drop = True
                    break
            similarity = _boundary_similarity(text, other)
            if similarity >= 0.9 and other_quality >= current_quality:
                if probe < idx or _looks_like_open_boundary(text, from_tail=True):
                    drop = True
                    break
        if not drop:
            kept.append(text)
    return kept


def _should_defer_long_split_segment(ctx, fallback_reason):
    if not ctx.get("long_split_segment") or not fallback_reason:
        return False
    return (
        fallback_reason.startswith("siliconflow_paused:")
        or fallback_reason.startswith("timeout>")
        or fallback_reason.startswith("error:")
    )


def _is_incomplete_long_split(total_segments, success_segments):
    if total_segments <= 1:
        return False
    if success_segments <= 0:
        return True
    if total_segments >= 3 and success_segments == 1:
        return True
    if total_segments >= 4 and (success_segments * 2) < total_segments:
        return True
    return False


def _split_box_for_truncated_retry(box, vertical):
    left, top, right, bottom = box
    length = (bottom - top) if vertical else (right - left)
    if length <= max(1, OCR_LONG_SPLIT_MIN_SUB_HEIGHT):
        return []
    overlap = max(0, min(OCR_LONG_SPLIT_SUB_OVERLAP, length // 5))
    mid = (top + bottom) // 2 if vertical else (left + right) // 2
    if vertical:
        first = (left, top, right, min(bottom, mid + overlap))
        second = (left, max(top, mid - overlap), right, bottom)
    else:
        first = (left, top, min(right, mid + overlap), bottom)
        second = (max(left, mid - overlap), top, right, bottom)
    return [b for b in (first, second) if b[2] > b[0] and b[3] > b[1]]


def _ocr_long_segment_with_retry(image, box, idx_tag, message_id, task_tid, ctx, base_event, image_key, depth=0):
    vertical = (box[3] - box[1]) >= (box[2] - box[0])
    short_side = (box[2] - box[0]) if vertical else (box[3] - box[1])
    scale = min(OCR_LONG_SPLIT_MAX_SCALE, max(1.0, OCR_LONG_SPLIT_TARGET_WIDTH / max(1, short_side)))
    seg_b64, meta = _encode_long_segment_b64(image, box, scale)
    if not seg_b64:
        return []

    seg_ctx = dict(ctx)
    seg_ctx["long_split_segment"] = True
    seg_ctx["long_split_parent"] = image_key
    seg_ctx["long_split_retry_truncate"] = True
    seg_ctx["long_split_no_cache"] = True
    seg_ctx["image_key"] = f"{image_key or message_id}#{idx_tag}"
    seg_ctx["segment_index"] = idx_tag
    seg_ctx["segment_box"] = box
    seg_message_id = f"{message_id}#{idx_tag}" if message_id else idx_tag
    _ocr_event(base_event(stage="preprocess", provider="long_split", status="segment",
                          segment_index=idx_tag, segment_box=list(box), segment_depth=depth,
                          segment_dimensions=f"{meta[0]}x{meta[1]}" if meta else None,
                          segment_size=meta[2] if meta else None))
    _, text = _ocr_one((seg_b64, seg_message_id), task_tid=task_tid, ctx=seg_ctx)
    if text == _OCR_RETRY_LATER:
        raise _LongSplitRetryLater(idx_tag)
    if text == _LONG_SPLIT_TRUNCATED:
        children = _split_box_for_truncated_retry(box, vertical)
        if depth >= OCR_LONG_SPLIT_MAX_DEPTH or not children:
            _ocr_event(base_event(stage="preprocess", provider="long_split", status="fallback_segment",
                                  segment_index=idx_tag, segment_box=list(box),
                                  segment_depth=depth, fallback_reason="min_sub_height_or_depth"))
            fallback_ctx = dict(seg_ctx)
            fallback_ctx["long_split_retry_truncate"] = False
            _, fallback_text = _ocr_one((seg_b64, f"{seg_message_id}#fallback"),
                                        task_tid=task_tid, ctx=fallback_ctx)
            if fallback_text == _OCR_RETRY_LATER:
                raise _LongSplitRetryLater(idx_tag)
            return [fallback_text] if fallback_text and fallback_text != NO_TEXT else []
        _ocr_event(base_event(stage="preprocess", provider="long_split", status="subsplit",
                              segment_index=idx_tag, segment_box=list(box),
                              segment_depth=depth, children=len(children)))
        parts = []
        for sub_idx, child in enumerate(children, 1):
            parts.extend(_ocr_long_segment_with_retry(
                image,
                child,
                f"{idx_tag}.{sub_idx}",
                message_id,
                task_tid,
                ctx,
                base_event,
                image_key,
                depth + 1,
            ))
        return parts
    return [text] if text and text != NO_TEXT else []


def _ocr_long_image_segments(b64_data, message_id, task_tid, ctx, base_event, img_hash, w, h):
    image = _decode_long_image(b64_data)
    segments = _iter_long_image_segments(b64_data)
    if not segments:
        return None
    image_key = ctx.get("image_key")
    _ocr_event(base_event(stage="preprocess", provider="long_split", status="split",
                          segments=len(segments), dimensions=f"{w}x{h}"))
    _ocr_log(
        f"[msg_id={message_id}] long image split dim={w}x{h} segments={len(segments)} "
        f"seg_height={OCR_LONG_SPLIT_SEG_HEIGHT} overlap={OCR_LONG_SPLIT_OVERLAP}",
        task_tid=task_tid,
    )
    segment_outputs = []
    success_segments = 0
    try:
        for idx, (seg_b64, box, meta) in enumerate(segments, 1):
            seg_parts = _ocr_long_segment_with_retry(
                image,
                box,
                f"seg{idx}",
                message_id,
                task_tid,
                ctx,
                base_event,
                image_key,
                depth=0,
            )
            if seg_parts:
                success_segments += 1
                seg_text = _merge_segment_texts(seg_parts)
                if seg_text:
                    segment_outputs.append({
                        "index": f"seg{idx}",
                        "box": box,
                        "text": seg_text,
                    })
    except _LongSplitRetryLater as exc:
        ctx["long_split_deferred"] = True
        _ocr_event(base_event(stage="preprocess", provider="long_split", status="deferred",
                              segments=len(segments), success_segments=success_segments,
                              fallback_reason=f"segment_retry_later:{exc.segment_index}"))
        _ocr_log(f"[msg_id={message_id}] long image deferred for retry at {exc.segment_index} "
                 f"success_segments={success_segments}/{len(segments)}",
                 "WARN", task_tid)
        return None
    merged = _merge_long_segment_outputs(
        segment_outputs, image, message_id, task_tid, ctx, base_event, image_key
    )
    if not merged:
        _ocr_event(base_event(stage="preprocess", provider="long_split", status="no_text",
                              segments=len(segments), output_len=0))
        return None
    if _is_incomplete_long_split(len(segments), success_segments):
        ctx["long_split_incomplete"] = True
        _ocr_event(base_event(stage="preprocess", provider="long_split", status="incomplete",
                              segments=len(segments), success_segments=success_segments,
                              output_len=len(merged), text_preview=merged[:200]))
        _ocr_log(f"[msg_id={message_id}] long image incomplete success_segments="
                 f"{success_segments}/{len(segments)} output_len={len(merged)}",
                 "WARN", task_tid)
        return None
    _cache_put(img_hash, merged, "long_split", "paddle-first")
    _ocr_event(base_event(stage="preprocess", provider="long_split", status="success",
                          segments=len(segments), success_segments=success_segments,
                          output_len=len(merged),
                          text_preview=merged[:200]))
    return merged


def _retry_paddle_after_primary_failure(b64_data, message_id, task_tid, ctx, base_event,
                                        img_hash, w, h, reason):
    if ctx.get("long_split_segment") or ctx.get("paddle_retry_active"):
        return None
    retry_ctx = dict(ctx)
    retry_ctx["paddle_retry_active"] = True
    retry_ctx["paddle_retry_reason"] = reason
    _ocr_event(base_event(stage="preprocess", provider="paddle_retry", status="start",
                          fallback_reason=reason, dimensions=f"{w}x{h}"))
    try:
        merged = _ocr_long_image_segments(
            b64_data, message_id, task_tid, retry_ctx, base_event, img_hash, w, h
        )
    except Exception as exc:
        _ocr_event(base_event(stage="preprocess", provider="paddle_retry", status="error",
                              fallback_reason=reason,
                              error_code=f"{type(exc).__name__}: {exc}"[:200]))
        _ocr_log(f"[msg_id={message_id}] paddle retry failed: {type(exc).__name__}: {exc}",
                 "ERROR", task_tid)
        return None
    if merged:
        _ocr_event(base_event(stage="preprocess", provider="paddle_retry", status="success",
                              fallback_reason=reason, output_len=len(merged),
                              text_preview=merged[:200]))
        return merged
    _ocr_event(base_event(stage="preprocess", provider="paddle_retry", status="no_text",
                          fallback_reason=reason, output_len=0))
    return None


def _maybe_remove_watermark_for_ocr(b64_data, msg_tag, image_key, task_tid):
    if _wm is None:
        return b64_data, {}
    try:
        raw = base64.b64decode(b64_data, validate=False)
        crop_bytes, crop_stats = _wm.red_region_crop(raw, image_key=image_key)
        if not crop_bytes:
            return b64_data, {
                "wm_detected": False,
                "wm_red_ratio": crop_stats.get("red_ratio"),
                "wm_reason": crop_stats.get("reason"),
            }
        crop_b64 = base64.b64encode(crop_bytes).decode("ascii")
        fields = {
            "wm_detected": True,
            "wm_red_ratio": crop_stats.get("red_ratio"),
            "wm_reason": f"red_crop:{crop_stats.get('reason')}",
            "wm_crop_box": crop_stats.get("crop_box"),
        }
        try:
            crop_text, finish_reason, _tokens = _call_siliconflow_ocr(
                crop_b64,
                _get_siliconflow_ocr_model(),
                OCR_WATERMARK_PROBE_TIMEOUT_SEC,
            )
        except Exception as exc:
            fields["wm_reason"] = f"red_crop:{crop_stats.get('reason')};probe_error:{type(exc).__name__}"
            return b64_data, fields
        cleaned_crop = _clean_ocr_text(crop_text)
        keywords = _load_watermark_keywords()
        hit = _wm.keyword_hit(cleaned_crop, keywords) if hasattr(_wm, "keyword_hit") else None
        fields.update({"wm_crop_text": cleaned_crop[:80], "wm_keyword": hit})
        if not hit:
            return b64_data, fields
        crop_box = crop_stats.get("crop_box")
        crop_rect = _wm._parse_crop_box(crop_box) if hasattr(_wm, "_parse_crop_box") else None
        if crop_rect:
            x0, y0, x1, y1 = crop_rect
            dims = str(crop_stats.get("dims") or "0x0").lower().split("x", 1)
            try:
                w, h = int(dims[0]), int(dims[1])
            except Exception:
                w, h = 0, 0
            crop_h_ratio = (y1 - y0) / max(1, h)
            crop_area_ratio = ((x1 - x0) * (y1 - y0)) / max(1, w * h)
            short_text_strip = (
                h <= 180
                and w / max(1, h) >= 3.0
                and crop_h_ratio >= 0.80
                and crop_area_ratio >= 0.25
            )
            if short_text_strip:
                strip_img, strip_stats = _wm.prepare_short_text_strip(
                    raw,
                    image_key=image_key,
                ) if hasattr(_wm, "prepare_short_text_strip") else (raw, {"applied": False, "reason": "unavailable"})
                fields.update({
                    "wm_applied": strip_stats.get("applied"),
                    "wm_ms": strip_stats.get("elapsed_ms"),
                    "wm_reason": f"keyword:{hit};short_text_strip:{strip_stats.get('reason')}",
                })
                _ocr_log(
                    f"{msg_tag} red watermark short text strip prepared "
                    f"keyword={hit} method={strip_stats.get('reason')} crop={cleaned_crop[:60]!r}",
                    task_tid=task_tid,
                )
                return base64.b64encode(strip_img).decode("ascii"), fields
        wm_min_ratio = getattr(_wm, "WM_RED_PROBE_MIN_RATIO", None)
        cleaned_img, wm = _wm.remove_red_watermark(
            raw,
            image_key=image_key,
            min_ratio=wm_min_ratio,
            crop_box=crop_stats.get("crop_box"),
            allow_large=True,
        )
        fields.update({
            "wm_applied": wm.get("applied"),
            "wm_ms": wm.get("elapsed_ms"),
            "wm_reason": f"keyword:{hit};{wm.get('reason')}",
        })
        if wm.get("applied"):
            _ocr_log(f"{msg_tag} red watermark removed keyword={hit} crop={cleaned_crop[:60]!r}", task_tid=task_tid)
            return base64.b64encode(cleaned_img).decode("ascii"), fields
        return b64_data, fields
    except Exception as exc:
        return b64_data, {"wm_applied": False, "wm_reason": f"wm_probe_error:{type(exc).__name__}"}


def _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid):
    b64_data = _prepare_minimax_m3_image_b64(b64_data, msg_tag)
    url = "http://39.99.128.225:19652/v1/chat/completions"
    model = _get_minimax_ocr_model()
    headers = {
        "Authorization": f"Bearer {_get_minimax_api_key()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_data}"}},
            {"type": "text", "text": OCR_PROMPT},
        ]}],
        "max_tokens": 2000,
        "temperature": 0.3,
    }
    _llm_log(f"{msg_tag} [CALL #{call_num}] POST {url} model={model}", "LLM_CALL", task_tid)
    req_start = _time.perf_counter()
    # (连接超时, 读超时):连不上时快速失败、快点触发网络熔断;读仍给足时间
    response = requests.post(url, headers=headers, json=payload,
                             timeout=(OCR_MINIMAX_CONNECT_TIMEOUT, OCR_TIMEOUT_SEC))
    elapsed_ms = int((_time.perf_counter() - req_start) * 1000)
    _llm_log(
        f"{msg_tag} [CALL #{call_num}] RESP status={response.status_code} "
        f"elapsed={elapsed_ms}ms response_body={response.text[:800]}",
        "LLM_RESP",
        task_tid,
    )
    if response.status_code != 200:
        raise RuntimeError(f"primary HTTP {response.status_code}: {response.text[:300]}")
    return _parse_minimax_response(response.json())


# SiliconFlow 各模型的 max_tokens(注意 DeepSeek-OCR max_seq_len=8192,需为图片留余量)
_SF_MAX_TOKENS = {
    "PaddlePaddle/PaddleOCR-VL-1.5": 8000,
    "deepseek-ai/DeepSeek-OCR": 4096,
}
OCR_PADDLE_SHORT_MAX_TOKENS = int(os.environ.get("OCR_PADDLE_SHORT_MAX_TOKENS", "512"))


def _is_short_text_image(width, height):
    long_side, short_side = max(width, height), min(width, height)
    return short_side <= 220 and long_side / max(1, short_side) >= 2.5


def _siliconflow_max_tokens_for_image(model, width, height):
    if _is_short_text_image(width, height):
        return min(OCR_PADDLE_SHORT_MAX_TOKENS, _SF_MAX_TOKENS.get(model, 4096))
    return _SF_MAX_TOKENS.get(model, 4096)


def _call_siliconflow_ocr(b64_data, model, timeout_sec, max_tokens=None):
    """调用 SiliconFlow OpenAI 兼容接口。返回 (text, finish_reason)。"""
    headers = {
        "Authorization": f"Bearer {_get_siliconflow_api_key()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens or _SF_MAX_TOKENS.get(model, 4096),
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_data}"}},
            {"type": "text", "text": SILICONFLOW_OCR_PROMPT},
        ]}],
    }
    response = requests.post(SILICONFLOW_URL, headers=headers, json=payload, timeout=timeout_sec)
    if response.status_code != 200:
        raise RuntimeError(f"siliconflow HTTP {response.status_code}: {response.text[:300]}")
    j = response.json()
    choice = (j.get("choices") or [{}])[0]
    text = (choice.get("message", {}).get("content") or "").strip()
    finish_reason = choice.get("finish_reason")
    total_tokens = (j.get("usage") or {}).get("total_tokens") or 0
    return text, finish_reason, total_tokens


def _should_skip_primary(size_bytes, w, h, ctx):
    """Legacy pre-skip helper, no longer used by the primary OCR route."""
    if size_bytes > OCR_PRIMARY_SKIP_BYTES:
        return f"big_bytes:{size_bytes}>{OCR_PRIMARY_SKIP_BYTES}"
    long_side, short_side = max(w, h), min(w, h)
    if OCR_PADDLE_SKIP_CHANNELS:
        if (ctx.get("channel_uuid") in OCR_PADDLE_SKIP_CHANNELS
                or ctx.get("channel_name") in OCR_PADDLE_SKIP_CHANNELS):
            # 慢 channel:只跳过长图(长边 > 阈值),小图仍走 Paddle
            if long_side > OCR_SLOW_CHANNEL_MAX_LONG:
                return f"slow_channel_long:{w}x{h}>{OCR_SLOW_CHANNEL_MAX_LONG}"
    return None


def _is_tiny_aux_image(w, h):
    long_side, short_side = max(w, h), min(w, h)
    return short_side <= 48 and long_side <= 128 and (w * h) <= 5000


def _resolve_b64(image_path_or_base64):
    if os.path.exists(image_path_or_base64):
        with open(image_path_or_base64, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    return image_path_or_base64


def _ocr_one(args, task_tid=None, ctx=None):
    """单图 OCR 路由。返回 (message_id, text_or_None)。

    ctx: {channel_name, channel_uuid, chat_id, image_key, attempts}
    """
    image_path_or_base64, message_id = args
    ctx = ctx or {}
    _load_runtime_tunables()
    image_key = ctx.get("image_key")
    channel_name = ctx.get("channel_name")
    chat_id = ctx.get("chat_id")
    attempts = int(ctx.get("attempts") or 0)
    msg_tag = f"[msg_id={message_id}]" if message_id else "[msg_id=unknown]"

    try:
        b64_data = _resolve_b64(image_path_or_base64)
    except Exception as exc:
        _ocr_log(f"{msg_tag} image load failed: {exc}", "ERROR", task_tid)
        return (message_id, None)

    img_hash = _image_sha256(b64_data)
    size_bytes, w, h = _image_meta(b64_data)
    if _is_tiny_aux_image(w, h):
        _ocr_event({
            "channel_name": channel_name,
            "channel_uuid": ctx.get("channel_uuid"),
            "chat_id": chat_id,
            "message_id": message_id,
            "image_key": image_key,
            "image_size": size_bytes,
            "dimensions": f"{w}x{h}",
            "attempts": attempts,
            "image_hash": img_hash[:16],
            "task_tid": task_tid,
            "stage": "primary",
            "provider": "tiny_guard",
            "status": "no_text",
            "drop_reason": "tiny_aux_image",
            "output_len": 0,
        })
        return (message_id, NO_TEXT)

    def base_event(**extra):
        ev = {"channel_name": channel_name, "channel_uuid": ctx.get("channel_uuid"),
              "chat_id": chat_id, "message_id": message_id, "image_key": image_key,
              "image_size": size_bytes, "dimensions": f"{w}x{h}", "attempts": attempts,
              "image_hash": img_hash[:16], "task_tid": task_tid}
        ev.update(extra)
        return ev

    # 0) 缓存命中
    cached = None if ctx.get("long_split_no_cache") else _cache_get(img_hash)
    if cached:
        _ocr_event(base_event(stage="cache", provider="cache", status="hit",
                              output_len=len(cached)))
        _ocr_log(f"{msg_tag} cache hit hash={img_hash[:12]} len={len(cached)}", task_tid=task_tid)
        return (message_id, cached)

    if _should_split_long_image(w, h, ctx):
        try:
            merged = _run_with_long_job_slot(
                lambda: _ocr_long_image_segments(b64_data, message_id, task_tid, ctx, base_event, img_hash, w, h),
                msg_tag,
                task_tid,
            )
            if merged:
                return (message_id, merged)
            if ctx.get("long_split_deferred") or ctx.get("long_split_incomplete"):
                return (message_id, None)
        except Exception as exc:
            _ocr_event(base_event(stage="preprocess", provider="long_split", status="error",
                                  error_code=f"{type(exc).__name__}: {exc}"[:200]))
            _ocr_log(f"{msg_tag} long image split failed: {type(exc).__name__}: {exc}",
                     "ERROR", task_tid)

    sf_available = _has_siliconflow_key_source()
    fallback_reason = None
    watermark_fields = {}
    if sf_available:
        b64_data, watermark_fields = _maybe_remove_watermark_for_ocr(b64_data, msg_tag, image_key, task_tid)

    # 1) 主路 Paddle(SiliconFlow):所有 attempt 都优先跑;仅在 Paddle 已尝试但结果不可用时才允许 MiniMax 兜底。
    if sf_available:
        sf_pause, sf_pr = _siliconflow_pause_remaining()
        if sf_pause > 0:
            fallback_reason = f"siliconflow_paused:{sf_pause}s"
            _ocr_event(base_event(stage="primary", provider="siliconflow", status="paused",
                                  fallback_reason=fallback_reason,
                                  **watermark_fields))
        else:
            model = _get_siliconflow_ocr_model()
            b64_for_paddle = b64_data
            wm_fields = watermark_fields
            # 客户端限流:撞 RPM/TPM 前主动等待。限流器是非关键优化,任何异常都不得打断 OCR。
            try:
                rl_handle, rl_waited = _sf_rate_limiter.acquire(OCR_SF_TOKEN_RESERVE)
            except Exception:
                rl_handle, rl_waited = None, 0.0
            if rl_waited > 0.5:
                _ocr_log(f"{msg_tag} siliconflow rate-limit waited {rl_waited:.1f}s", task_tid=task_tid)
            sf_tokens = OCR_SF_TOKEN_RESERVE
            t0 = _time.perf_counter()
            try:
                try:
                    with _paddle_semaphore:
                        max_tokens = _siliconflow_max_tokens_for_image(model, w, h)
                        text, finish_reason, sf_tokens = _call_siliconflow_ocr(
                            b64_for_paddle, model, OCR_PRIMARY_TIMEOUT_SEC, max_tokens=max_tokens
                        )
                finally:
                    try:
                        _sf_rate_limiter.reconcile(rl_handle, sf_tokens)
                    except Exception:
                        pass
                latency_ms = int((_time.perf_counter() - t0) * 1000)
                cleaned = _clean_ocr_text(text)
                verdict = _classify_ocr_text(cleaned)
                truncated = finish_reason == "length"
                _reset_siliconflow_breaker()
                if verdict == "good" and not truncated:
                    _cache_put(img_hash, cleaned, "siliconflow", model)
                    _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                          prompt_version=PROMPT_VERSION_SILICONFLOW,
                                          latency_ms=latency_ms, status="success", verdict=verdict,
                                          finish_reason=finish_reason, output_len=len(cleaned),
                                          text_preview=cleaned[:200], **wm_fields))
                    _ocr_log(f"{msg_tag} success provider=siliconflow model={model} "
                             f"len={len(cleaned)} time={latency_ms}ms", task_tid=task_tid)
                    return (message_id, cleaned)
                # Paddle 重复短句/循环幻觉不是 MiniMax 触发条件,只拒绝本次结果。
                if verdict == "loop" and not truncated:
                    _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                          prompt_version=PROMPT_VERSION_SILICONFLOW,
                                          latency_ms=latency_ms, status="reject", verdict=verdict,
                                          finish_reason=finish_reason, fallback_reason="loop_rejected",
                                          output_len=len(cleaned), text_preview=cleaned[:200], **wm_fields))
                    retry_text = _retry_paddle_after_primary_failure(
                        b64_data, message_id, task_tid, ctx, base_event, img_hash, w, h, "loop_rejected"
                    )
                    if retry_text:
                        return (message_id, retry_text)
                    _ocr_log(f"{msg_tag} primary reject loop provider=siliconflow "
                             f"time={latency_ms}ms -> no usable paddle retry", "WARN", task_tid)
                    return (message_id, None)

                # 主路结果不可用:受控转 MiniMax,但 MiniMax 结果仍要通过质量门控。
                fallback_reason = "truncated" if truncated else verdict  # empty|loop|truncated
                if truncated and ctx.get("long_split_segment") and ctx.get("long_split_retry_truncate"):
                    _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                          prompt_version=PROMPT_VERSION_SILICONFLOW,
                                          latency_ms=latency_ms, status="retry_split",
                                          verdict=verdict, finish_reason=finish_reason,
                                          fallback_reason="truncated_retry_split",
                                          output_len=len(cleaned), text_preview=cleaned[:200], **wm_fields))
                    _ocr_log(f"{msg_tag} primary truncated -> retry smaller split",
                             "WARN", task_tid)
                    return (message_id, _LONG_SPLIT_TRUNCATED)
                # Paddle 判空:可配置为不二次确认,直接终态"无文字"。
                if verdict == "empty" and not truncated and not OCR_PRIMARY_EMPTY_FALLBACK:
                    _ocr_event(base_event(
                        stage="primary", provider="siliconflow", model=model,
                        prompt_version=PROMPT_VERSION_SILICONFLOW, latency_ms=latency_ms,
                        status="no_text", verdict=verdict, finish_reason=finish_reason,
                        output_len=0, drop_reason="paddle_empty_no_fallback", **wm_fields))
                    _ocr_log(
                        f"{msg_tag} DROP no_text reason=paddle_empty_no_fallback "
                        f"channel={channel_name} channel_uuid={ctx.get('channel_uuid')} "
                        f"chat={chat_id} image_key={image_key} "
                        f"size={size_bytes} dim={w}x{h} time={latency_ms}ms",
                        "WARN", task_tid)
                    return (message_id, NO_TEXT)
                _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                      prompt_version=PROMPT_VERSION_SILICONFLOW,
                                      latency_ms=latency_ms, status="reject", verdict=verdict,
                                      finish_reason=finish_reason, fallback_reason=fallback_reason,
                                      output_len=len(cleaned), text_preview=cleaned[:200], **wm_fields))
                retry_text = _retry_paddle_after_primary_failure(
                    b64_data, message_id, task_tid, ctx, base_event, img_hash, w, h, fallback_reason
                )
                if retry_text:
                    return (message_id, retry_text)
                _ocr_log(f"{msg_tag} primary reject ({fallback_reason}) provider=siliconflow "
                         f"time={latency_ms}ms -> paddle retry exhausted", "WARN", task_tid)
            except requests.exceptions.Timeout:
                latency_ms = int((_time.perf_counter() - t0) * 1000)
                fallback_reason = f"timeout>{OCR_PRIMARY_TIMEOUT_SEC}s"
                _reset_siliconflow_breaker()
                _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                      prompt_version=PROMPT_VERSION_SILICONFLOW, latency_ms=latency_ms,
                                      status="timeout", fallback_reason=fallback_reason, **wm_fields))
                retry_text = _retry_paddle_after_primary_failure(
                    b64_data, message_id, task_tid, ctx, base_event, img_hash, w, h, fallback_reason
                )
                if retry_text:
                    return (message_id, retry_text)
                _ocr_log(f"{msg_tag} primary TIMEOUT>{OCR_PRIMARY_TIMEOUT_SEC}s -> paddle retry exhausted",
                         "WARN", task_tid)
            except Exception as exc:
                latency_ms = int((_time.perf_counter() - t0) * 1000)
                fallback_reason = f"error:{type(exc).__name__}"
                if _is_siliconflow_breaker_error(exc):
                    breaker_paused, breaker_count = _register_siliconflow_breaker_error(str(exc))
                    if breaker_paused:
                        _ocr_log(f"{msg_tag} siliconflow breaker pause armed streak={breaker_count} "
                                 f"window={OCR_SILICONFLOW_BREAKER_WINDOW_SEC}s",
                                 "WARN", task_tid)
                else:
                    _reset_siliconflow_breaker()
                _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                      prompt_version=PROMPT_VERSION_SILICONFLOW, latency_ms=latency_ms,
                                      status="error", error_code=str(exc)[:200],
                                      fallback_reason=fallback_reason, **wm_fields))
                retry_text = _retry_paddle_after_primary_failure(
                    b64_data, message_id, task_tid, ctx, base_event, img_hash, w, h, fallback_reason
                )
                if retry_text:
                    return (message_id, retry_text)
                _ocr_log(f"{msg_tag} primary error {type(exc).__name__}: {exc} -> paddle retry exhausted",
                         "ERROR", task_tid)
    elif not sf_available:
        fallback_reason = "no_siliconflow_key"
        _ocr_event(base_event(stage="primary", provider="siliconflow", status="error",
                              error_code="SiliconFlow key not configured",
                              fallback_reason=fallback_reason))
        return (message_id, None)

    # 2) MiniMax: optional emergency fallback after Paddle retry is exhausted.
    if not OCR_MINIMAX_FALLBACK_ENABLED:
        if fallback_reason == "empty":
            _ocr_event(base_event(stage="primary", provider="siliconflow", status="no_text",
                                  fallback_reason=fallback_reason,
                                  drop_reason="paddle_empty_after_retry_no_minimax",
                                  output_len=0))
            return (message_id, NO_TEXT)
        _ocr_event(base_event(stage="fallback", provider="minimax", status="disabled",
                              fallback_reason=fallback_reason,
                              error_code="OCR_MINIMAX_FALLBACK_ENABLED=0"))
        if _should_defer_long_split_segment(ctx, fallback_reason):
            return (message_id, _OCR_RETRY_LATER)
        return (message_id, None)
    if not _has_minimax_key_source():
        _ocr_event(base_event(stage="fallback", provider="minimax", status="error",
                              error_code="MiniMax key not configured", fallback_reason=fallback_reason))
        return (message_id, None)
    if _is_minimax_disabled():
        _ocr_event(base_event(stage="fallback", provider="minimax", status="disabled",
                              fallback_reason=fallback_reason))
        return (message_id, None)
    pause_remaining, pause_reason = _minimax_quota_pause_remaining()
    if pause_remaining > 0:
        _ocr_event(base_event(stage="fallback", provider="minimax", status="quota_paused",
                              error_code=f"pause {pause_remaining}s: {pause_reason}",
                              fallback_reason=fallback_reason))
        _llm_log(f"{msg_tag} MiniMax quota pause active {pause_remaining}s: {pause_reason}",
                 "WARN", task_tid)
        if ctx.get("long_split_segment"):
            return (message_id, _OCR_RETRY_LATER)
        return (message_id, None)

    model = _get_minimax_ocr_model()
    call_num = _increment_llm_count()
    t0 = _time.perf_counter()
    try:
        with _minimax_semaphore:
            text = _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid)
    except Exception as exc:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        # 敏感图(1026):永久拒绝,重试无用 → 终态丢弃,避免无限循环
        if _is_minimax_sensitive_error(exc):
            _ocr_event(base_event(stage="fallback", provider="minimax", model=model,
                                  prompt_version=PROMPT_VERSION_MINIMAX, latency_ms=latency_ms,
                                  status="no_text", error_code=str(exc)[:200],
                                  fallback_reason=fallback_reason, drop_reason="minimax_sensitive"))
            _ocr_log(f"{msg_tag} DROP no_text reason=minimax_sensitive channel={channel_name} "
                     f"image_key={image_key}: {exc}", "WARN", task_tid)
            return (message_id, NO_TEXT)
        status = "error"
        if _is_invalid_minimax_key_error(exc):
            _disable_minimax(str(exc)); status = "key_invalid"
        elif _is_minimax_quota_error(exc):
            _pause_minimax_for_quota(str(exc)); status = "quota_error"
        elif _is_minimax_network_error(exc):
            # 网络抽风:短暂熔断,避免反复 90s 硬刚把 worker 槽位占死(拖停 Paddle)
            _pause_minimax_for_quota("minimax network error", pause_sec=OCR_MINIMAX_NET_PAUSE_SEC)
            status = "net_pause"
        _ocr_event(base_event(stage="fallback", provider="minimax", model=model,
                              prompt_version=PROMPT_VERSION_MINIMAX, latency_ms=latency_ms,
                              status=status, error_code=str(exc)[:200], fallback_reason=fallback_reason))
        _llm_log(f"{msg_tag} MiniMax failed: {type(exc).__name__}: {exc}", "ERROR", task_tid)
        if ctx.get("long_split_segment") and status in ("quota_error", "net_pause"):
            return (message_id, _OCR_RETRY_LATER)
        return (message_id, None)

    latency_ms = int((_time.perf_counter() - t0) * 1000)
    if text:
        cleaned = _clean_ocr_text(text)
        verdict = _classify_ocr_text(cleaned)
        if verdict == "good":
            _cache_put(img_hash, cleaned, "minimax", model)
            _ocr_event(base_event(stage="fallback", provider="minimax", model=model,
                                  prompt_version=PROMPT_VERSION_MINIMAX, latency_ms=latency_ms,
                                  status="success", verdict=verdict, output_len=len(cleaned),
                                  fallback_reason=fallback_reason, text_preview=cleaned[:200],
                                  **watermark_fields))
            _ocr_log(f"{msg_tag} success provider=minimax len={len(cleaned)} time={latency_ms}ms",
                     task_tid=task_tid)
            return (message_id, cleaned)
        _ocr_event(base_event(stage="fallback", provider="minimax", model=model,
                              prompt_version=PROMPT_VERSION_MINIMAX, latency_ms=latency_ms,
                              status="reject", verdict=verdict, output_len=len(cleaned),
                              fallback_reason=fallback_reason, text_preview=cleaned[:200],
                              **watermark_fields))
        _ocr_log(f"{msg_tag} reject provider=minimax verdict={verdict} len={len(cleaned)} "
                 f"time={latency_ms}ms", "WARN", task_tid)
        return (message_id, None)

    # MiniMax 也判空 → 终态"无文字",从队列移除,不再churn
    _ocr_event(base_event(stage="fallback", provider="minimax", model=model,
                          prompt_version=PROMPT_VERSION_MINIMAX, latency_ms=latency_ms,
                          status="no_text", fallback_reason=fallback_reason, output_len=0,
                          drop_reason="minimax_empty"))
    _ocr_log(
        f"{msg_tag} DROP no_text reason=minimax_empty channel={channel_name} "
        f"channel_uuid={ctx.get('channel_uuid')} chat={chat_id} image_key={image_key} "
        f"size={size_bytes} dim={w}x{h} time={latency_ms}ms", "WARN", task_tid)
    return (message_id, NO_TEXT)


def ocr(image_path_or_base64, message_id=None, task_tid=None, ctx=None):
    _, text = _ocr_one((image_path_or_base64, message_id), task_tid=task_tid, ctx=ctx)
    return text


def ocr_batch(items, max_workers=None, task_tid=None, contexts=None):
    """批量 OCR,保序。

    items: [(img_b64_or_path, message_id), ...]
    contexts: 可选,与 items 等长的 ctx dict 列表(channel/chat/image_key/attempts)。
    """
    if not items:
        return []

    _load_runtime_tunables()
    workers = max_workers or OCR_MAX_WORKERS
    results = [None] * len(items)
    successes = 0
    errors = 0
    if contexts is None:
        contexts = [None] * len(items)

    normal_queue = deque()
    long_queue = deque()
    for idx, (img_b64, _msg_id) in enumerate(items):
        ctx = contexts[idx] or {}
        if _is_long_job_batch_item(img_b64, ctx):
            long_queue.append(idx)
        else:
            normal_queue.append(idx)

    long_limit = _long_image_job_limit
    _llm_log(
        f"[BATCH] start total={len(items)} workers={workers} normal={len(normal_queue)} "
        f"long={len(long_queue)} long_workers={long_limit}",
        "BATCH",
        task_tid,
    )
    batch_start = _time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {}
        inflight_long = 0

        def submit_one(idx, is_long):
            nonlocal inflight_long
            img_b64, msg_id = items[idx]
            future = executor.submit(_ocr_one, (img_b64, msg_id), task_tid, contexts[idx])
            futures[future] = (idx, is_long)
            if is_long:
                inflight_long += 1

        def refill_futures():
            while len(futures) < workers:
                if normal_queue:
                    submit_one(normal_queue.popleft(), False)
                    continue
                if long_queue and inflight_long < long_limit:
                    submit_one(long_queue.popleft(), True)
                    continue
                break

        refill_futures()
        while futures:
            done, _pending = concurrent.futures.wait(
                tuple(futures.keys()),
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for future in done:
                idx, is_long = futures.pop(future)
                if is_long:
                    inflight_long = max(0, inflight_long - 1)
                try:
                    _, text = future.result()
                    results[idx] = text
                    if text is not None:
                        successes += 1
                    else:
                        errors += 1
                except Exception as exc:
                    _ocr_log(f"[BATCH] item idx={idx} exception: {exc}", "ERROR", task_tid)
                    results[idx] = None
                    errors += 1
            refill_futures()

    elapsed_ms = int((_time.perf_counter() - batch_start) * 1000)
    total_llm = _get_llm_count_today()
    _llm_log(
        f"[BATCH] done total={len(items)} success={successes} error={errors} "
        f"elapsed={elapsed_ms}ms today_total_llm_calls={total_llm}",
        "BATCH_DONE",
        task_tid,
    )
    _ocr_log(
        f"[BATCH SUMMARY] total={len(items)} success={successes} error={errors} "
        f"elapsed={elapsed_ms}ms today_llm_calls={total_llm}",
        task_tid=task_tid,
    )
    return results


if __name__ == "__main__":
    if len(sys.argv) > 1:
        msg_id = sys.argv[2] if len(sys.argv) > 2 else None
        print(ocr(sys.argv[1], message_id=msg_id))
