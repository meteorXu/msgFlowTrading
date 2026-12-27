"""ocr_engine.py - ?? OCR ???SiliconFlow Paddle ?? + ?? + ?? + ???????"""

import base64
import concurrent.futures
import datetime
import difflib
import hashlib
import html
import io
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
from state_store import atomic_write_json, read_json, remove_if_exists, safe_state_key

try:
    import wm_remove as _wm  # OpenCV 去红水印(仅小聊天图;缺 cv2 时下方自动降级)
except Exception:
    _wm = None

try:
    import wm_text_locate as _wm_locate  # 本地 RapidOCR 精准水印定位
except Exception:
    _wm_locate = None

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 禁用 requests 库的代理，避免读取 Windows Internet 设置中的代理配置
os.environ.pop('HTTP_PROXY', None)
os.environ.pop('HTTPS_PROXY', None)
os.environ.pop('http_proxy', None)
os.environ.pop('https_proxy', None)
os.environ['NO_PROXY'] = '*'

BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
OCR_MAX_WORKERS = int(os.environ.get("OCR_MAX_WORKERS", "6"))
OCR_TIMEOUT_SEC = int(os.environ.get("OCR_TIMEOUT_SEC", "90"))
# 主路(Paddle)业务超时:超过即放弃,转兜底。是"业务阈值"而非"模型判死线"。
OCR_PRIMARY_TIMEOUT_SEC = int(os.environ.get("OCR_PRIMARY_TIMEOUT_SEC", "90"))
DEFAULT_SILICONFLOW_OCR_MODEL = "PaddlePaddle/PaddleOCR-VL-1.5"
SILICONFLOW_URL = os.environ.get("SILICONFLOW_URL", "https://api.siliconflow.cn/v1/chat/completions")
SILICONFLOW_OCR_MODEL = os.environ.get("SILICONFLOW_OCR_MODEL", DEFAULT_SILICONFLOW_OCR_MODEL)
DEFAULT_AISTUDIO_OCR_MODEL = "PaddleOCR-VL-1.6"
AISTUDIO_OCR_JOB_URL = os.environ.get("AISTUDIO_OCR_JOB_URL", "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs")
AISTUDIO_OCR_MODEL = os.environ.get("AISTUDIO_OCR_MODEL", DEFAULT_AISTUDIO_OCR_MODEL)
AISTUDIO_OCR_DAILY_PAGE_LIMIT = int(os.environ.get("AISTUDIO_OCR_DAILY_PAGE_LIMIT", "20000"))
AISTUDIO_OCR_POLL_SEC = float(os.environ.get("AISTUDIO_OCR_POLL_SEC", "2"))

# MiniMax OCR 兜底配置
DEFAULT_MINIMAX_OCR_MODEL = "MiniMax-M3"
MINIMAX_OCR_API_KEY = os.environ.get("MINIMAX_OCR_API_KEY", "")
MINIMAX_OCR_MODEL = os.environ.get("MINIMAX_OCR_MODEL", DEFAULT_MINIMAX_OCR_MODEL)
# 直连 MiniMax 官方的 Anthropic 兼容端点。
#
# 原来默认走自建代理（39.99.128.225）——那是本机上的代理，随时可能被关：
# 代理一挂，OCR 整条管线就停摆，而且报错只表现为 timeout，看不出是代理没了。
# 2026-11-27 实测（生产机）：同一把 key 直连 api.minimax.cn 2.4 秒返回 200，
# 走代理则上游超时。生产 unit 早已指向直连，这里把代码默认也对齐 ——
# 免得哪次「环境变量没带上」就悄悄退回代理。
MINIMAX_OCR_DEFAULT_ENDPOINT = "https://api.minimax.cn/anthropic/v1/messages"
MINIMAX_OCR_ENDPOINT = os.environ.get("MINIMAX_OCR_ENDPOINT", MINIMAX_OCR_DEFAULT_ENDPOINT)
MINIMAX_OCR_TIMEOUT_SEC = int(os.environ.get("MINIMAX_OCR_TIMEOUT_SEC", "90"))

DEFAULT_ANYTOKENS_OCR_ENDPOINT = "https://anytokens.cc/v1/chat/completions"
DEFAULT_ANYTOKENS_OCR_MODEL = "MiniMax-M3.1-Flash"
ANYTOKENS_OCR_API_KEY = os.environ.get("ANYTOKENS_OCR_API_KEY", "")
ANYTOKENS_OCR_ENDPOINT = os.environ.get("ANYTOKENS_OCR_ENDPOINT", DEFAULT_ANYTOKENS_OCR_ENDPOINT)
ANYTOKENS_OCR_MODEL = os.environ.get("ANYTOKENS_OCR_MODEL", DEFAULT_ANYTOKENS_OCR_MODEL)
ANYTOKENS_OCR_TIMEOUT_SEC = int(os.environ.get("ANYTOKENS_OCR_TIMEOUT_SEC", "60"))

VERIFIED_VISION_MODELS = {
    "minimax-m3",
    "minimax-m3.1-flash",
    "minimax-m4",
    "deepseek-v4-flash",
    "deepseek-v4.1-flash",
    "deepseek-v4.1-flash-1017",
    "glm-5.3-flash",
    "glm-5.4",
    "kimi-k3",
    "kimi-k3.1-pro",
    "qwen3.8-max",
    "qwen4-max",
    "hy4std",
}

_LEGACY_VISION_PATTERNS = (
    re.compile(r"^glm-.*(vl|vision|4v)", re.I),
    re.compile(r"qwen.*-?vl", re.I),
    re.compile(r"qwen2-vl", re.I),
    re.compile(r"deepseek.*(vl|vision)", re.I),
)


def _is_vision_model(model):
    normalized = str(model or "").strip().lower()
    if normalized in VERIFIED_VISION_MODELS:
        return True
    return any(pattern.search(normalized) for pattern in _LEGACY_VISION_PATTERNS)

# 本机代理地址 —— 不允许作为 OCR 端点（代理随时会关）。
# 命中就换回直连默认端点，并记一条日志说明为什么换了。
MINIMAX_OCR_BLOCKED_PROXY_HOSTS = ("39.99.128.225",)

# 独立并发上限
OCR_PADDLE_MAX_WORKERS = int(os.environ.get("OCR_PADDLE_MAX_WORKERS", "6"))
_paddle_semaphore = threading.Semaphore(OCR_PADDLE_MAX_WORKERS)
OCR_AISTUDIO_MAX_WORKERS = int(os.environ.get("OCR_AISTUDIO_MAX_WORKERS", "4"))
_aistudio_semaphore = threading.Semaphore(OCR_AISTUDIO_MAX_WORKERS)
OCR_MINIMAX_MAX_WORKERS = int(os.environ.get("OCR_MINIMAX_MAX_WORKERS", "4"))
_minimax_semaphore = threading.Semaphore(OCR_MINIMAX_MAX_WORKERS)

# SiliconFlow 客户端限流(RPM + TPM)。官方上限:RPM≤1000、TPM≤80000。
# 因为 worker 的全局 OCR 租约保证任意时刻只有一个进程在跑 OCR,
# 所以"进程内"滑动窗口即可约束"全局"速率。留 10%+ 余量,撞限前主动等待,把 429 熔断降为兜底。
OCR_SF_RPM_LIMIT = int(os.environ.get("OCR_SF_RPM_LIMIT", "800"))
OCR_SF_TPM_LIMIT = int(os.environ.get("OCR_SF_TPM_LIMIT", "64000"))
OCR_SF_TOKEN_RESERVE = int(os.environ.get("OCR_SF_TOKEN_RESERVE", "2500"))  # 璋冪敤鍓嶉鍗?鍝嶅簲鍚庢寜瀹為檯 usage 鏍℃
OCR_SF_RATE_MAX_WAIT = int(os.environ.get("OCR_SF_RATE_MAX_WAIT", "20"))    # 绛夊緟涓婇檺,瓒呰繃鍒欐斁琛?浜ょ粰 429 鐔旀柇鍏滃簳)


_SF_LOCK_STALE_SEC = 5


def _normalize_sf_account_id(raw):
    value = re.sub(r"[^a-zA-Z0-9_.-]+", "-", str(raw or "default")).strip("-._")
    return value or "default"


class _SlidingRateLimiter:
    """Per-account 60s sliding window over RPM and TPM."""

    def __init__(self, account_id="default", rpm_limit=None, tpm_limit=None, max_wait=None):
        self.account_id = _normalize_sf_account_id(account_id)
        self.rpm_limit = int(rpm_limit or OCR_SF_RPM_LIMIT)
        self.tpm_limit = int(tpm_limit or OCR_SF_TPM_LIMIT)
        self.max_wait = int(max_wait or OCR_SF_RATE_MAX_WAIT)
        self.rate_file = STATE_DIR / f"sf_rate_window.{self.account_id}.json"
        self.lock_file = STATE_DIR / f"sf_rate_window.{self.account_id}.lock"
        self._lock = threading.Lock()
        self._counter = 0

    def _next_rid(self):
        with self._lock:
            self._counter += 1
            return f"{self.account_id}:{os.getpid()}-{threading.get_ident()}-{self._counter}"

    def _flock(self, timeout_sec=3):
        start = _time.time()
        while _time.time() - start < timeout_sec:
            try:
                fd = os.open(str(self.lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                return True
            except FileExistsError:
                try:
                    if _time.time() - os.path.getmtime(self.lock_file) > _SF_LOCK_STALE_SEC:
                        os.unlink(self.lock_file)
                        continue
                except OSError:
                    pass
                _time.sleep(0.01)
            except PermissionError:
                _time.sleep(0.01)
            except OSError:
                _time.sleep(0.01)
        return False

    def _funlock(self):
        try:
            os.unlink(self.lock_file)
        except OSError:
            pass

    def _read(self, now):
        try:
            return [e for e in json.loads(self.rate_file.read_text(encoding="utf-8")) if now - e[0] <= 60]
        except Exception:
            return []

    def _write(self, window):
        tmp = self.rate_file.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(window), encoding="utf-8")
            tmp.replace(self.rate_file)
        except Exception:
            pass

    def _estimate_wait(self, window, reserve, now):
        if not window:
            return 0.0
        ordered = sorted(window, key=lambda entry: entry[0])
        prefix_tokens = [0]
        for entry in ordered:
            prefix_tokens.append(prefix_tokens[-1] + int(entry[1] or 0))
        total = len(ordered)
        for drop_count in range(0, total + 1):
            remaining_reqs = total - drop_count
            remaining_tokens = prefix_tokens[-1] - prefix_tokens[drop_count]
            if remaining_reqs < self.rpm_limit and remaining_tokens + reserve <= self.tpm_limit:
                if drop_count == 0:
                    return 0.0
                return max(0.0, ordered[drop_count - 1][0] + 60.0 - now)
        return max(0.0, ordered[-1][0] + 60.0 - now)

    def peek_wait(self, reserve):
        if not self._flock(timeout_sec=0.2):
            return 0.0
        try:
            now = _time.time()
            return self._estimate_wait(self._read(now), reserve, now)
        finally:
            self._funlock()

    def acquire(self, reserve):
        rid = self._next_rid()
        start = _time.time()
        while True:
            if self._flock():
                try:
                    now = _time.time()
                    window = self._read(now)
                    wait_sec = self._estimate_wait(window, reserve, now)
                    if wait_sec <= 0 or (now - start) >= self.max_wait:
                        window.append([now, reserve, rid])
                        self._write(window)
                        return rid, now - start
                finally:
                    self._funlock()
            elif (_time.time() - start) >= self.max_wait:
                return rid, _time.time() - start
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


class _SiliconFlowAccountPool:
    def __init__(self, accounts):
        self._accounts = [dict(acc) for acc in accounts]
        self._lock = threading.Lock()
        for acc in self._accounts:
            acc.setdefault("inflight", 0)
            acc.setdefault("dispatch_count", 0)

    @property
    def accounts(self):
        return list(self._accounts)

    def acquire_account(self, reserve_tokens, preferred_account_id=None):
        with self._lock:
            if preferred_account_id:
                preferred_id = _normalize_sf_account_id(preferred_account_id)
                for acc in self._accounts:
                    if acc["id"] != preferred_id and acc.get("name") != preferred_account_id:
                        continue
                    pause_remaining, pause_reason = _siliconflow_pause_remaining(acc["id"])
                    if pause_remaining > 0:
                        return None, pause_remaining, pause_reason
                    acc["inflight"] += 1
                    acc["dispatch_count"] += 1
                    return dict(acc), 0, None
                return None, 0, "no_account"
            best = None
            best_score = None
            paused = []
            for acc in self._accounts:
                pause_remaining, pause_reason = _siliconflow_pause_remaining(acc["id"])
                if pause_remaining > 0:
                    paused.append((pause_remaining, pause_reason, acc))
                    continue
                wait_sec = acc["rate_limiter"].peek_wait(reserve_tokens)
                score = (round(wait_sec, 3), int(acc["inflight"]), int(acc["dispatch_count"]), acc["id"])
                if best_score is None or score < best_score:
                    best = acc
                    best_score = score
            if best is None:
                if paused:
                    paused.sort(key=lambda item: (item[0], item[2]["id"]))
                    pause_remaining, pause_reason, _acc = paused[0]
                    return None, pause_remaining, pause_reason
                return None, 0, "no_account"
            best["inflight"] += 1
            best["dispatch_count"] += 1
            return dict(best), 0, None

    def release_account(self, account_id):
        account_id = _normalize_sf_account_id(account_id)
        with self._lock:
            for acc in self._accounts:
                if acc["id"] == account_id:
                    acc["inflight"] = max(0, int(acc.get("inflight", 0)) - 1)
                    return


_sf_rate_limiter = _SlidingRateLimiter("default")

# Legacy thresholds kept for env compatibility. The current OCR route no longer pre-skips Paddle.
# 注意:worker 在下载阶段已把 >500KB 的图压到 ≤2048px,所以引擎拿到的图很少是绝对大图;
# "长图"按长宽比界定才有效(细长截图压缩后仍保留比例)。Paddle 主路超时是最终安全网。
OCR_PRIMARY_SKIP_BYTES = int(os.environ.get("OCR_PRIMARY_SKIP_BYTES", str(1024 * 1024)))   # 压缩后 >1MB = 极密集
OCR_PRIMARY_SKIP_DIM = int(os.environ.get("OCR_PRIMARY_SKIP_DIM", "2400"))                  # 长边 >2400px(抓未压缩大图)
OCR_PRIMARY_SKIP_ASPECT = float(os.environ.get("OCR_PRIMARY_SKIP_ASPECT", "3.5"))           # 长宽比 ≥3.5 = 长图
OCR_PRIMARY_SKIP_ASPECT_MIN_LONG = int(os.environ.get("OCR_PRIMARY_SKIP_ASPECT_MIN_LONG", "1800"))  # 且长边 ≥1800px
# 慢 channel 名单(channel_uuid 或 channel_name,逗号分隔):这些频道只跳过长图主路,
# 小图仍走 Paddle。
OCR_LONG_SPLIT_ENABLED = os.environ.get("OCR_LONG_SPLIT_ENABLED", "1") not in ("0", "false", "False", "")
OCR_LONG_SPLIT_ASPECT = float(os.environ.get("OCR_LONG_SPLIT_ASPECT", "6"))
OCR_LONG_SPLIT_MIN_LONG = int(os.environ.get("OCR_LONG_SPLIT_MIN_LONG", "3000"))
OCR_LONG_SPLIT_SEG_HEIGHT = int(os.environ.get("OCR_LONG_SPLIT_SEG_HEIGHT", "900"))
OCR_LONG_SPLIT_OVERLAP = int(os.environ.get("OCR_LONG_SPLIT_OVERLAP", "160"))
OCR_LONG_SPLIT_TARGET_WIDTH = int(os.environ.get("OCR_LONG_SPLIT_TARGET_WIDTH", "1100"))
OCR_LONG_SPLIT_MAX_SCALE = float(os.environ.get("OCR_LONG_SPLIT_MAX_SCALE", "3"))
OCR_LONG_SPLIT_MAX_SEGMENTS = int(os.environ.get("OCR_LONG_SPLIT_MAX_SEGMENTS", "24"))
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
# 因此保持短指令,同时明确要求保留换行和空行。
SILICONFLOW_OCR_PROMPT = os.environ.get(
    "SILICONFLOW_OCR_PROMPT",
    "OCR. Preserve every line break and blank line exactly; output only visible text.",
)
PROMPT_VERSION_SILICONFLOW = "sf-layout-v2"

# 终态"无文字"哨兵:区别于 None(瞬时失败需重试)。worker 见到它=该图确实无字,
# 从队列移除、不再重试、不入正文。
NO_TEXT = "\x00__OCR_NO_TEXT__\x00"
_LONG_SPLIT_TRUNCATED = "\x00__OCR_LONG_SPLIT_TRUNCATED__\x00"
_OCR_RETRY_LATER = "\x00__OCR_RETRY_LATER__\x00"
# 供应商「永久性拒绝」哨兵（内容安全）：这张图问这个供应商没戏了，
# 换一家，别再回队列问同一个供应商。
_OCR_PROVIDER_REJECTED = "\x00__OCR_PROVIDER_REJECTED__\x00"
# Paddle 返回空时是否直接视为终态无字
OCR_PRIMARY_EMPTY_FALLBACK = os.environ.get("OCR_PRIMARY_EMPTY_FALLBACK", "1") not in ("0", "false", "False", "")


class _LongSplitRetryLater(Exception):
    def __init__(self, segment_index):
        super().__init__(segment_index)
        self.segment_index = segment_index


def _long_split_progress_path(image_key, img_hash):
    key = safe_state_key(image_key or img_hash[:24] or "unknown")
    return STATE_DIR / f"long_split_progress_{key}.json"


def _save_long_split_progress(image_key, img_hash, w, h, total_segments, segment_outputs_by_index):
    path = _long_split_progress_path(image_key, img_hash)
    segments = []
    for idx in range(1, total_segments + 1):
        item = segment_outputs_by_index.get(f"seg{idx}")
        if not item or not item.get("text"):
            continue
        segments.append({
            "index": item.get("index"),
            "box": list(item.get("box") or []),
            "text": item.get("text"),
        })
    if not segments:
        remove_if_exists(path)
        return
    atomic_write_json(path, {
        "image_key": image_key,
        "image_hash": img_hash,
        "dimensions": [w, h],
        "total_segments": total_segments,
        "segments": segments,
    })


def _load_long_split_progress(image_key, img_hash, w, h, total_segments):
    path = _long_split_progress_path(image_key, img_hash)
    data = read_json(path, {})
    if not isinstance(data, dict):
        remove_if_exists(path)
        return {}
    if data.get("image_hash") != img_hash:
        remove_if_exists(path)
        return {}
    if data.get("dimensions") != [w, h]:
        remove_if_exists(path)
        return {}
    if int(data.get("total_segments") or 0) != int(total_segments or 0):
        remove_if_exists(path)
        return {}
    out = {}
    for item in data.get("segments") or []:
        if not isinstance(item, dict):
            continue
        idx_tag = str(item.get("index") or "").strip()
        box = item.get("box")
        text = item.get("text")
        if not idx_tag or not isinstance(box, list) or len(box) != 4 or not text:
            continue
        out[idx_tag] = {
            "index": idx_tag,
            "box": tuple(int(v) for v in box),
            "text": str(text),
        }
    if not out:
        remove_if_exists(path)
    return out


def _clear_long_split_progress(image_key, img_hash):
    remove_if_exists(_long_split_progress_path(image_key, img_hash))

_siliconflow_api_key = None
_siliconflow_accounts = None
_siliconflow_account_pool = None
_aistudio_api_token = None
_env_files_loaded = False
_provider_state_lock = threading.Lock()
# SiliconFlow 杞婚噺鐔旀柇鐘舵€?
_siliconflow_pause_until_by_account = {}
_siliconflow_pause_reason_by_account = {}

_SILICONFLOW_KEY_ENV_NAMES = (
    "SILICONFLOW_API_KEY",
    "SiliconFlow_API_KEY",
)

_AISTUDIO_TOKEN_ENV_NAMES = (
    "AISTUDIO_OCR_TOKEN",
    "PADDLEOCR_AISTUDIO_TOKEN",
    "BAIDU_PADDLEOCR_TOKEN",
)

_MINIMAX_OCR_TOKEN_ENV_NAMES = (
    "MINIMAX_OCR_API_KEY",
    "MINIMAX_API_KEY",
)

_ENV_FILE_NAMES = (
    ".env.local",
    ".env.production",
    ".env",
)

_ENV_KEYS_TO_IMPORT = {
    "ANYTOKENS_OCR_API_KEY",
    "ANYTOKENS_OCR_ENDPOINT",
    "ANYTOKENS_OCR_MODEL",
    "ANYTOKENS_OCR_TIMEOUT_SEC",
    "LLM_FIRST_FALLBACK_API_KEY",
    "SILICONFLOW_API_KEY",
    "SiliconFlow_API_KEY",
    "SILICONFLOW_API_KEYS",
    "SILICONFLOW_ACCOUNTS_JSON",
    "SILICONFLOW_OCR_MODEL",
    "SILICONFLOW_URL",
    "SILICONFLOW_OCR_PROMPT",
    "AISTUDIO_OCR_TOKEN",
    "PADDLEOCR_AISTUDIO_TOKEN",
    "BAIDU_PADDLEOCR_TOKEN",
    "AISTUDIO_OCR_JOB_URL",
    "AISTUDIO_OCR_MODEL",
    "AISTUDIO_OCR_DAILY_PAGE_LIMIT",
    "AISTUDIO_OCR_POLL_SEC",
    "OCR_PRIMARY_TIMEOUT_SEC",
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
    "OCR_SF_RPM_LIMIT",
    "OCR_SF_TPM_LIMIT",
    "OCR_SF_TOKEN_RESERVE",
    "OCR_SF_RATE_MAX_WAIT",
    "OCR_WATERMARK_PROBE_TIMEOUT_SEC",
    "OCR_PADDLE_SHORT_MAX_TOKENS",
    "OCR_AISTUDIO_MAX_WORKERS",
    "OCR_MINIMAX_MAX_WORKERS",
    "MINIMAX_OCR_API_KEY",
    "MINIMAX_OCR_MODEL",
    "MINIMAX_OCR_ENDPOINT",
    "MINIMAX_OCR_TIMEOUT_SEC",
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


def _sync_provider_lane_semaphores():
    global OCR_AISTUDIO_MAX_WORKERS, OCR_MINIMAX_MAX_WORKERS
    global _aistudio_semaphore, _minimax_semaphore

    try:
        new_aistudio = max(1, int(os.environ.get("OCR_AISTUDIO_MAX_WORKERS", OCR_AISTUDIO_MAX_WORKERS)))
    except Exception:
        new_aistudio = OCR_AISTUDIO_MAX_WORKERS
    try:
        new_minimax = max(1, int(os.environ.get("OCR_MINIMAX_MAX_WORKERS", OCR_MINIMAX_MAX_WORKERS)))
    except Exception:
        new_minimax = OCR_MINIMAX_MAX_WORKERS

    with _provider_state_lock:
        if new_aistudio != OCR_AISTUDIO_MAX_WORKERS:
            OCR_AISTUDIO_MAX_WORKERS = new_aistudio
            _aistudio_semaphore = threading.Semaphore(new_aistudio)
        if new_minimax != OCR_MINIMAX_MAX_WORKERS:
            OCR_MINIMAX_MAX_WORKERS = new_minimax
            _minimax_semaphore = threading.Semaphore(new_minimax)


def _load_runtime_tunables():
    global _tunables_loaded
    global OCR_PRIMARY_TIMEOUT_SEC, OCR_PRIMARY_EMPTY_FALLBACK
    global OCR_PRIMARY_SKIP_BYTES, OCR_PRIMARY_SKIP_DIM
    global OCR_PRIMARY_SKIP_ASPECT, OCR_PRIMARY_SKIP_ASPECT_MIN_LONG
    global OCR_LONG_SPLIT_ENABLED, OCR_LONG_SPLIT_ASPECT, OCR_LONG_SPLIT_MIN_LONG
    global OCR_LONG_SPLIT_SEG_HEIGHT, OCR_LONG_SPLIT_OVERLAP, OCR_LONG_SPLIT_TARGET_WIDTH
    global OCR_LONG_SPLIT_MAX_SCALE, OCR_LONG_SPLIT_MAX_SEGMENTS
    global OCR_LONG_SPLIT_MIN_SUB_HEIGHT, OCR_LONG_SPLIT_MAX_DEPTH, OCR_LONG_SPLIT_SUB_OVERLAP
    global OCR_LONG_JOB_MAX_WORKERS
    global OCR_PADDLE_SKIP_CHANNELS, SILICONFLOW_OCR_PROMPT, OCR_SLOW_CHANNEL_MAX_LONG
    global OCR_WATERMARK_PROBE_TIMEOUT_SEC
    global OCR_SF_RPM_LIMIT, OCR_SF_TPM_LIMIT, OCR_SF_TOKEN_RESERVE, OCR_SF_RATE_MAX_WAIT
    global OCR_PADDLE_SHORT_MAX_TOKENS
    global OCR_AISTUDIO_MAX_WORKERS, OCR_MINIMAX_MAX_WORKERS
    global AISTUDIO_OCR_JOB_URL, AISTUDIO_OCR_MODEL, AISTUDIO_OCR_DAILY_PAGE_LIMIT, AISTUDIO_OCR_POLL_SEC
    global MINIMAX_OCR_API_KEY, MINIMAX_OCR_MODEL, MINIMAX_OCR_ENDPOINT, MINIMAX_OCR_TIMEOUT_SEC
    global ANYTOKENS_OCR_API_KEY, ANYTOKENS_OCR_ENDPOINT, ANYTOKENS_OCR_MODEL, ANYTOKENS_OCR_TIMEOUT_SEC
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
    OCR_SLOW_CHANNEL_MAX_LONG = _i("OCR_SLOW_CHANNEL_MAX_LONG", OCR_SLOW_CHANNEL_MAX_LONG)
    OCR_WATERMARK_PROBE_TIMEOUT_SEC = _i("OCR_WATERMARK_PROBE_TIMEOUT_SEC", OCR_WATERMARK_PROBE_TIMEOUT_SEC)
    OCR_SF_RPM_LIMIT = _i("OCR_SF_RPM_LIMIT", OCR_SF_RPM_LIMIT)
    OCR_SF_TPM_LIMIT = _i("OCR_SF_TPM_LIMIT", OCR_SF_TPM_LIMIT)
    OCR_SF_TOKEN_RESERVE = _i("OCR_SF_TOKEN_RESERVE", OCR_SF_TOKEN_RESERVE)
    OCR_SF_RATE_MAX_WAIT = _i("OCR_SF_RATE_MAX_WAIT", OCR_SF_RATE_MAX_WAIT)
    OCR_PADDLE_SHORT_MAX_TOKENS = _i("OCR_PADDLE_SHORT_MAX_TOKENS", OCR_PADDLE_SHORT_MAX_TOKENS)
    OCR_AISTUDIO_MAX_WORKERS = _i("OCR_AISTUDIO_MAX_WORKERS", OCR_AISTUDIO_MAX_WORKERS)
    OCR_MINIMAX_MAX_WORKERS = _i("OCR_MINIMAX_MAX_WORKERS", OCR_MINIMAX_MAX_WORKERS)
    AISTUDIO_OCR_JOB_URL = os.environ.get("AISTUDIO_OCR_JOB_URL", AISTUDIO_OCR_JOB_URL).strip() or AISTUDIO_OCR_JOB_URL
    AISTUDIO_OCR_MODEL = os.environ.get("AISTUDIO_OCR_MODEL", AISTUDIO_OCR_MODEL).strip() or AISTUDIO_OCR_MODEL
    AISTUDIO_OCR_DAILY_PAGE_LIMIT = _i("AISTUDIO_OCR_DAILY_PAGE_LIMIT", AISTUDIO_OCR_DAILY_PAGE_LIMIT)
    AISTUDIO_OCR_POLL_SEC = _f("AISTUDIO_OCR_POLL_SEC", AISTUDIO_OCR_POLL_SEC)
    _sync_long_job_scheduler()
    MINIMAX_OCR_API_KEY = os.environ.get("MINIMAX_OCR_API_KEY", MINIMAX_OCR_API_KEY) or MINIMAX_OCR_API_KEY
    MINIMAX_OCR_MODEL = os.environ.get("MINIMAX_OCR_MODEL", MINIMAX_OCR_MODEL) or MINIMAX_OCR_MODEL
    MINIMAX_OCR_ENDPOINT = os.environ.get("MINIMAX_OCR_ENDPOINT", MINIMAX_OCR_ENDPOINT) or MINIMAX_OCR_ENDPOINT
    MINIMAX_OCR_TIMEOUT_SEC = _i("MINIMAX_OCR_TIMEOUT_SEC", MINIMAX_OCR_TIMEOUT_SEC)
    ANYTOKENS_OCR_API_KEY = os.environ.get("ANYTOKENS_OCR_API_KEY", ANYTOKENS_OCR_API_KEY) or ANYTOKENS_OCR_API_KEY
    ANYTOKENS_OCR_ENDPOINT = os.environ.get("ANYTOKENS_OCR_ENDPOINT", ANYTOKENS_OCR_ENDPOINT) or ANYTOKENS_OCR_ENDPOINT
    ANYTOKENS_OCR_MODEL = os.environ.get("ANYTOKENS_OCR_MODEL", ANYTOKENS_OCR_MODEL) or ANYTOKENS_OCR_MODEL
    ANYTOKENS_OCR_TIMEOUT_SEC = _i("ANYTOKENS_OCR_TIMEOUT_SEC", ANYTOKENS_OCR_TIMEOUT_SEC)
    _sync_provider_lane_semaphores()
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
    # Production web env lives at /app/msgflowweb.env, a sibling of both
    # /app/msgFlowWeb and /app/msgflowtrading. Keep it last so a local .env can
    # still override it when running from a checkout.
    paths.append(BASE_DIR.parent / "msgflowweb.env")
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


def _read_key_from_env(names):
    _load_env_files_once()
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return name, value
    return None, ""


def _build_siliconflow_account(name, api_key, url=None, model=None, rpm_limit=None, tpm_limit=None,
                              max_wait=None, rate_limiter=None):
    account_name = (str(name or "siliconflow").strip() or "siliconflow")
    account_id = _normalize_sf_account_id(account_name)
    limiter = rate_limiter or _SlidingRateLimiter(account_id, rpm_limit, tpm_limit, max_wait)
    return {
        "id": account_id,
        "name": account_name,
        "api_key": str(api_key).strip(),
        "url": (str(url or SILICONFLOW_URL).strip() or SILICONFLOW_URL),
        "model": (str(model or SILICONFLOW_OCR_MODEL).strip() or DEFAULT_SILICONFLOW_OCR_MODEL),
        "rpm_limit": int(rpm_limit or OCR_SF_RPM_LIMIT),
        "tpm_limit": int(tpm_limit or OCR_SF_TPM_LIMIT),
        "rate_max_wait": int(max_wait or OCR_SF_RATE_MAX_WAIT),
        "rate_limiter": limiter,
    }


def _finalize_siliconflow_accounts(accounts):
    seen = set()
    finalized = []
    for index, raw in enumerate(accounts, start=1):
        acc = dict(raw)
        base_id = _normalize_sf_account_id(acc.get("id") or acc.get("name") or f"sf-{index}")
        account_id = base_id
        suffix = 2
        while account_id in seen:
            account_id = f"{base_id}-{suffix}"
            suffix += 1
        seen.add(account_id)
        acc["id"] = account_id
        acc["name"] = str(acc.get("name") or account_id)
        acc["api_key"] = str(acc.get("api_key") or "").strip()
        acc["url"] = str(acc.get("url") or SILICONFLOW_URL).strip() or SILICONFLOW_URL
        acc["model"] = str(acc.get("model") or SILICONFLOW_OCR_MODEL).strip() or DEFAULT_SILICONFLOW_OCR_MODEL
        acc["rpm_limit"] = int(acc.get("rpm_limit") or OCR_SF_RPM_LIMIT)
        acc["tpm_limit"] = int(acc.get("tpm_limit") or OCR_SF_TPM_LIMIT)
        acc["rate_max_wait"] = int(acc.get("rate_max_wait") or OCR_SF_RATE_MAX_WAIT)
        limiter = acc.get("rate_limiter")
        if not isinstance(limiter, _SlidingRateLimiter) or getattr(limiter, "account_id", None) != account_id:
            limiter = _SlidingRateLimiter(account_id, acc["rpm_limit"], acc["tpm_limit"], acc["rate_max_wait"])
        acc["rate_limiter"] = limiter
        finalized.append(acc)
    return finalized


def _reset_siliconflow_account_cache():
    global _siliconflow_accounts, _siliconflow_account_pool, _siliconflow_api_key, _aistudio_api_token
    _siliconflow_accounts = None
    _siliconflow_account_pool = None
    _siliconflow_api_key = None
    _aistudio_api_token = None


def _parse_siliconflow_accounts_json(raw):
    try:
        payload = json.loads(raw)
    except Exception as exc:
        raise RuntimeError(f"invalid SILICONFLOW_ACCOUNTS_JSON: {exc}")
    if not isinstance(payload, list):
        raise RuntimeError("SILICONFLOW_ACCOUNTS_JSON must be a list")
    accounts = []
    for index, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            continue
        api_key = str(item.get("api_key") or item.get("apiKey") or item.get("key") or "").strip()
        if not api_key:
            continue
        accounts.append(_build_siliconflow_account(
            item.get("name") or f"sf-{index}",
            api_key,
            url=item.get("url") or item.get("endpoint"),
            model=item.get("model"),
            rpm_limit=item.get("rpm") or item.get("rpm_limit") or item.get("rpmLimit"),
            tpm_limit=item.get("tpm") or item.get("tpm_limit") or item.get("tpmLimit"),
            max_wait=item.get("rate_max_wait") or item.get("rateMaxWait"),
        ))
    return accounts


def _get_siliconflow_accounts():
    global _siliconflow_accounts
    if _siliconflow_accounts is not None:
        return _siliconflow_accounts

    _load_env_files_once()
    accounts = []

    accounts_json = (os.environ.get("SILICONFLOW_ACCOUNTS_JSON") or "").strip()
    if accounts_json:
        accounts.extend(_parse_siliconflow_accounts_json(accounts_json))

    if not accounts:
        multi_keys = (os.environ.get("SILICONFLOW_API_KEYS") or "").strip()
        if multi_keys:
            parts = [part.strip() for part in re.split(r"[\r\n,]+", multi_keys) if part.strip()]
            for index, api_key in enumerate(parts, start=1):
                accounts.append(_build_siliconflow_account(f"sf-{index}", api_key))

    if not accounts:
        env_name, value = _read_key_from_env(_SILICONFLOW_KEY_ENV_NAMES)
        if value:
            accounts.append(_build_siliconflow_account("sf-1", value, rate_limiter=_sf_rate_limiter))
            print(f"[OCR] SiliconFlow key loaded from env {env_name} (len={len(value)})", file=sys.stderr)

    _siliconflow_accounts = _finalize_siliconflow_accounts([acc for acc in accounts if acc.get("api_key")])
    return _siliconflow_accounts


def _get_siliconflow_account_pool():
    global _siliconflow_account_pool
    if _siliconflow_account_pool is None:
        _siliconflow_account_pool = _SiliconFlowAccountPool(_get_siliconflow_accounts())
    return _siliconflow_account_pool


def _has_siliconflow_key_source() -> bool:
    return bool(_get_siliconflow_accounts())


def _get_siliconflow_api_key():
    global _siliconflow_api_key
    if _siliconflow_api_key is not None:
        return _siliconflow_api_key
    accounts = _get_siliconflow_accounts()
    if accounts:
        _siliconflow_api_key = accounts[0]["api_key"]
        return _siliconflow_api_key
    raise RuntimeError("Unable to load SiliconFlow API key. Set SILICONFLOW_API_KEY or SILICONFLOW_API_KEYS.")


def _get_siliconflow_ocr_model(account=None):
    _load_env_files_once()
    if account and account.get("model"):
        return str(account["model"]).strip() or DEFAULT_SILICONFLOW_OCR_MODEL
    return os.environ.get("SILICONFLOW_OCR_MODEL", DEFAULT_SILICONFLOW_OCR_MODEL).strip() or DEFAULT_SILICONFLOW_OCR_MODEL


def _aistudio_quota_state_file(day=None):
    day = day or datetime.date.today().isoformat()
    return STATE_DIR / f"aistudio_ocr_quota_{day}.json"


def _aistudio_quota_lock_file(day=None):
    day = day or datetime.date.today().isoformat()
    return STATE_DIR / f"aistudio_ocr_quota_{day}.lock"


def _aistudio_quota_lock(timeout_sec=3):
    lock_file = _aistudio_quota_lock_file()
    start = _time.time()
    while _time.time() - start < timeout_sec:
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if _time.time() - os.path.getmtime(lock_file) > _SF_LOCK_STALE_SEC:
                    os.unlink(lock_file)
                    continue
            except OSError:
                pass
            _time.sleep(0.01)
        except OSError:
            _time.sleep(0.01)
    return False


def _aistudio_quota_unlock():
    try:
        os.unlink(_aistudio_quota_lock_file())
    except OSError:
        pass


def _read_aistudio_quota_state(day=None):
    path = _aistudio_quota_state_file(day)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    return {
        "day": str(data.get("day") or (day or datetime.date.today().isoformat())),
        "used_pages": int(data.get("used_pages") or 0),
        "reserved_pages": int(data.get("reserved_pages") or 0),
        "success_pages": int(data.get("success_pages") or 0),
        "failed_pages": int(data.get("failed_pages") or 0),
        "updated_at": str(data.get("updated_at") or ""),
    }


def _write_aistudio_quota_state(state, day=None):
    atomic_write_json(_aistudio_quota_state_file(day), {
        "day": state["day"],
        "used_pages": int(state.get("used_pages") or 0),
        "reserved_pages": int(state.get("reserved_pages") or 0),
        "success_pages": int(state.get("success_pages") or 0),
        "failed_pages": int(state.get("failed_pages") or 0),
        "updated_at": datetime.datetime.now().isoformat(),
    })


def _reserve_aistudio_pages(pages=1):
    pages = max(1, int(pages or 1))
    if not _aistudio_quota_lock():
        raise RuntimeError("aistudio quota lock timeout")
    try:
        state = _read_aistudio_quota_state()
        projected = int(state["used_pages"]) + int(state["reserved_pages"]) + pages
        if projected > max(1, AISTUDIO_OCR_DAILY_PAGE_LIMIT):
            remaining = max(0, AISTUDIO_OCR_DAILY_PAGE_LIMIT - int(state["used_pages"]) - int(state["reserved_pages"]))
            raise RuntimeError(f"aistudio daily quota exceeded remaining={remaining}")
        state["reserved_pages"] += pages
        _write_aistudio_quota_state(state)
        return pages
    finally:
        _aistudio_quota_unlock()


def _reconcile_aistudio_pages(reserved_pages, success=True):
    reserved_pages = max(1, int(reserved_pages or 1))
    if not _aistudio_quota_lock():
        return
    try:
        state = _read_aistudio_quota_state()
        state["reserved_pages"] = max(0, int(state["reserved_pages"]) - reserved_pages)
        state["used_pages"] += reserved_pages
        if success:
            state["success_pages"] += reserved_pages
        else:
            state["failed_pages"] += reserved_pages
        _write_aistudio_quota_state(state)
    finally:
        _aistudio_quota_unlock()


def _get_aistudio_api_token():
    global _aistudio_api_token
    if _aistudio_api_token is not None:
        return _aistudio_api_token
    _load_env_files_once()
    _env_name, value = _read_key_from_env(_AISTUDIO_TOKEN_ENV_NAMES)
    if not value:
        raise RuntimeError("Unable to load AIStudio OCR token. Set AISTUDIO_OCR_TOKEN.")
    _aistudio_api_token = value
    return _aistudio_api_token


def _has_aistudio_token_source() -> bool:
    try:
        return bool(_get_aistudio_api_token())
    except Exception:
        return False


_minimax_api_token = None

def _get_minimax_api_token():
    global _minimax_api_token
    # 后台下发的 key 优先 —— 管理后台改完立刻生效，不用改服务器。
    remote_key = _runtime_secret("minimax_api_key")
    if remote_key:
        _minimax_api_token = remote_key
        return _minimax_api_token
    if _minimax_api_token is not None:
        return _minimax_api_token
    _load_env_files_once()
    _env_name, value = _read_key_from_env(_MINIMAX_OCR_TOKEN_ENV_NAMES)
    if not value:
        raise RuntimeError("Unable to load MiniMax OCR API key. Set MINIMAX_OCR_API_KEY.")
    _minimax_api_token = value
    return _minimax_api_token


def _has_minimax_key_source() -> bool:
    try:
        return bool(_get_minimax_api_token())
    except Exception:
        return False


def _get_anytokens_api_token():
    _load_runtime_tunables()
    token = (ANYTOKENS_OCR_API_KEY or os.environ.get("LLM_FIRST_FALLBACK_API_KEY", "")).strip()
    if token:
        return token
    _load_env_files_once()
    _env_name, value = _read_key_from_env(("ANYTOKENS_OCR_API_KEY", "LLM_FIRST_FALLBACK_API_KEY"))
    return value


def _has_anytokens_key_source() -> bool:
    try:
        return bool(_get_anytokens_api_token())
    except Exception:
        return False


def _minimax_endpoint_host(url):
    """从 URL 里取出主机名（认 http/https 两种写法）。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    rest = raw.split("://", 1)[-1]
    host = rest.split("/", 1)[0].split("?", 1)[0]
    if "@" in host:
        host = host.split("@", 1)[-1]
    if host.startswith("["):          # [::1]:port
        host = host[1:].split("]", 1)[0]
    elif ":" in host:
        host = host.split(":", 1)[0]
    return host.strip().lower()


def _resolve_minimax_endpoint(raw_url):
    """把配错的端点掰回直连。

    本机代理随时会被关掉 —— 挂着它等于把 OCR 的命脉交给一个随时会断的进程，
    而且失败只表现为 timeout，根本看不出是代理没了。所以这里直接拒绝它。
    """
    url = str(raw_url or "").strip()
    # 后台下发的端点优先（管理后台可以改），其次是环境变量，最后官方默认。
    remote_endpoint = _runtime_secret("minimax_ocr_endpoint")
    if remote_endpoint:
        url = remote_endpoint
    host = _minimax_endpoint_host(url)
    if host and host in MINIMAX_OCR_BLOCKED_PROXY_HOSTS:
        print(f"[OCR] MINIMAX_OCR_ENDPOINT={url} 是本机代理（随时会关），改用直连 "
              f"{MINIMAX_OCR_DEFAULT_ENDPOINT}", file=sys.stderr, flush=True)
        return MINIMAX_OCR_DEFAULT_ENDPOINT
    return url or MINIMAX_OCR_DEFAULT_ENDPOINT


# ── 后台下发的运行时密钥 ────────────────────────────────────────────────────
# 管理后台 /admin/settings 里改的 MiniMax key 与 OCR 端点，由 worker 定期
# 从 Web 拉下来写到这个文件，OCR 侧直接读 —— 这样换 key 不用再改服务器上的
# systemd unit，Web 端和采集端也永远是同一把。
RUNTIME_SECRETS_FILE = STATE_DIR / "runtime_secrets.json"
# 文件超过这个时间就当没更新过（拉取失败时保留旧值，但不能一直用旧值）。
RUNTIME_SECRETS_MAX_AGE_SEC = int(os.environ.get("RUNTIME_SECRETS_MAX_AGE_SEC", "900"))


def _read_runtime_secrets():
    """读后台下发的运行时密钥（没有或太旧就返回 None）。"""
    try:
        stat = RUNTIME_SECRETS_FILE.stat()
        if (_time.time() - stat.st_mtime) > RUNTIME_SECRETS_MAX_AGE_SEC:
            return None
        data = json.loads(RUNTIME_SECRETS_FILE.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _runtime_secret(name):
    secrets = _read_runtime_secrets()
    if not secrets:
        return ""
    return str(secrets.get(name) or "").strip()


# ── MiniMax 熔断 ────────────────────────────────────────────────────────────
# MiniMax 现在是主路。它要是挂了，每张图都得先等它 90 秒超时才轮到兜底，
# 队列反而更堵。连续失败几次就先把它从主路里摘掉一段时间，让 SiliconFlow
# 顶上；它恢复了（成功一次）再自动放回来。
OCR_MINIMAX_BREAKER_THRESHOLD = int(os.environ.get("OCR_MINIMAX_BREAKER_THRESHOLD", "3"))
OCR_MINIMAX_BREAKER_WINDOW_SEC = int(os.environ.get("OCR_MINIMAX_BREAKER_WINDOW_SEC", "60"))
OCR_MINIMAX_PAUSE_SEC = int(os.environ.get("OCR_MINIMAX_PAUSE_SEC", "120"))

_minimax_pause_until = 0.0
_minimax_pause_reason = None
_minimax_breaker_count = 0
_minimax_breaker_last_error_ts = 0.0


def _minimax_breaker_state_file():
    return STATE_DIR / "minimax_ocr_breaker_state.json"


def _read_minimax_breaker_state():
    try:
        data = json.loads(_minimax_breaker_state_file().read_text(encoding="utf-8-sig"))
        return (int(data.get("count") or 0),
                float(data.get("lastErrorTs") or 0),
                float(data.get("pauseUntilTs") or 0),
                data.get("reason"))
    except Exception:
        return 0, 0.0, 0.0, None


def _write_minimax_breaker_state(count, last_error_ts, pause_until, reason):
    path = _minimax_breaker_state_file()
    tmp = path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps({
            "count": int(count or 0),
            "lastErrorTs": float(last_error_ts or 0),
            "pauseUntilTs": float(pause_until or 0),
            "pauseUntilIso": (datetime.datetime.fromtimestamp(pause_until).isoformat()
                              if pause_until else None),
            "reason": str(reason) if reason else None,
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _minimax_pause_remaining():
    """还剩多少秒不让 MiniMax 当主路（0 表示没在熔断）。"""
    global _minimax_pause_until, _minimax_pause_reason
    with _provider_state_lock:
        _count, _last_ts, file_until, file_reason = _read_minimax_breaker_state()
        if file_until > _minimax_pause_until:
            _minimax_pause_until = file_until
            _minimax_pause_reason = file_reason
        remaining = max(0, int(_minimax_pause_until - _time.time()))
        return remaining, _minimax_pause_reason


def _register_minimax_error(reason):
    """记一次失败；连续失败到阈值就把 MiniMax 暂时踢出主路。"""
    global _minimax_pause_until, _minimax_pause_reason
    global _minimax_breaker_count, _minimax_breaker_last_error_ts
    now = _time.time()
    reason_text = str(reason)[:200]
    with _provider_state_lock:
        count, last_ts, file_until, _file_reason = _read_minimax_breaker_state()
        if (now - last_ts) > OCR_MINIMAX_BREAKER_WINDOW_SEC:
            count = 0
        count += 1
        pause_until = max(file_until, _minimax_pause_until)
        if count >= max(1, OCR_MINIMAX_BREAKER_THRESHOLD):
            pause_until = now + OCR_MINIMAX_PAUSE_SEC
            count = 0
            _minimax_pause_reason = reason_text
        _minimax_breaker_count = count
        _minimax_breaker_last_error_ts = now
        _minimax_pause_until = pause_until
        _write_minimax_breaker_state(count, now, pause_until, reason_text)
        paused = pause_until > now
    if paused:
        print(f"[OCR] minimax 熔断 {OCR_MINIMAX_PAUSE_SEC}s（连续 {OCR_MINIMAX_BREAKER_THRESHOLD} 次失败）："
              f"{reason_text}", file=sys.stderr, flush=True)
    return paused


def _reset_minimax_breaker():
    """成功一次就认为它恢复了，清掉熔断状态。"""
    global _minimax_pause_until, _minimax_pause_reason
    global _minimax_breaker_count, _minimax_breaker_last_error_ts
    with _provider_state_lock:
        _minimax_breaker_count = 0
        _minimax_breaker_last_error_ts = 0.0
        _minimax_pause_until = 0.0
        _minimax_pause_reason = None
        _write_minimax_breaker_state(0, 0.0, 0.0, None)


def _configured_primary_provider_order():
    raw = str(os.environ.get("OCR_PRIMARY_PROVIDER_ORDER") or "").strip()
    sf_accounts = _get_siliconflow_accounts()
    sf_slots = [str(acc.get("name") or acc.get("id")) for acc in sf_accounts if acc.get("api_key")]
    # MiniMax 直连排第一：
    #   2026-11-27 生产实测同一批图 —— MiniMax 直连 4~7 秒一张，
    #   SiliconFlow 的 PaddleOCR-VL 要 80 秒以上（整批 16 张跑 5 分钟）。
    #   原来 minimax 排在最后 + 按 hash 轮转，只有 1/N 的图轮到它当主路，
    #   于是绝大多数图都卡在 80 秒那条路上，队列一天堆 3800 多张。
    # SiliconFlow / AIStudio 留作兜底：MiniMax 熔断或失败时接着上。
    default_order = ["minimax"] + list(sf_slots) + ["aistudio"]
    if not raw:
        return default_order

    valid = {"siliconflow", "aistudio", "minimax"}
    sf_slot_map = {slot.lower(): slot for slot in sf_slots}
    ordered = []
    for token in raw.split(","):
        provider = token.strip()
        provider_lc = provider.lower()
        if provider_lc == "siliconflow":
            for slot in sf_slots:
                if slot not in ordered:
                    ordered.append(slot)
            continue
        if provider_lc in sf_slot_map:
            slot = sf_slot_map[provider_lc]
            if slot not in ordered:
                ordered.append(slot)
            continue
        if provider_lc in valid and provider_lc not in ordered:
            ordered.append(provider_lc)
    return ordered or default_order


def _primary_provider_slots():
    sf_accounts = _get_siliconflow_accounts()
    remaining, _reason = _minimax_pause_remaining()
    available = {
        "aistudio": _has_aistudio_token_source(),
        # 熔断期间把 MiniMax 从主路里摘掉 —— 否则每张图都要先等它超时。
        "minimax": _has_minimax_key_source() and remaining <= 0,
    }
    sf_slots = {str(acc.get("name") or acc.get("id")) for acc in sf_accounts if acc.get("api_key")}
    slots = []
    for provider in _configured_primary_provider_order():
        if provider in sf_slots:
            slots.append(provider)
        elif available.get(provider):
            slots.append(provider)
    return slots


def _provider_dispatch_offset(img_hash, message_id=None, ctx=None):
    ctx = ctx or {}
    key = str(ctx.get("image_key") or message_id or img_hash or "").strip()
    if not key:
        return 0
    digest = hashlib.sha1(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def _resolve_primary_provider_order(img_hash, message_id=None, ctx=None):
    """这一张图按什么顺序试各家。

    MiniMax 固定排第一（直连、4~7 秒一张），其余各家之间仍然按 hash 轮转 ——
    轮转是为了在兜底时把 SiliconFlow 的几个账号摊匀，不该把 MiniMax 也摊开：
    一旦摊开，主路就又回到 80 秒那条道上了。
    """
    slots = _primary_provider_slots()
    if not slots:
        return []
    pinned = [slot for slot in slots if str(slot).lower() == "minimax"]
    rest = [slot for slot in slots if str(slot).lower() != "minimax"]
    if len(rest) <= 1:
        return pinned + rest
    offset = _provider_dispatch_offset(img_hash, message_id=message_id, ctx=ctx) % len(rest)
    return pinned + list(rest[offset:] + rest[:offset])


def _find_siliconflow_account(account_name_or_id):
    key = str(account_name_or_id or "").strip()
    if not key:
        return None
    key_id = _normalize_sf_account_id(key)
    for acc in _get_siliconflow_accounts():
        if acc.get("id") == key_id or str(acc.get("name") or "").strip() == key:
            return dict(acc)
    return None


def _is_siliconflow_provider_slot(provider):
    return _find_siliconflow_account(provider) is not None


def _utf8_text(response):
    """按 UTF-8 解码响应体。

    requests 对没有 charset 的 text/* 响应默认用 ISO-8859-1（RFC 2616），
    于是 UTF-8 的中文会被解成乱码。CDN 上的 .jsonl 结果文件正是这种响应 ——
    结果是 OCR 出来的中文全变成"ìÊñπü¥"这类字符，而且再解码一次就变成
    U+FFFD，原始字节彻底丢失（2026-11-07 在「李梦尘」频道上发现）。
    """
    encoding = (response.encoding or "").lower()
    if not encoding or encoding in ("iso-8859-1", "latin-1", "latin_1"):
        response.encoding = "utf-8"
    return response.text

def _extract_aistudio_markdown_text(result_obj):
    def _flatten_html_table(markdown_text):
        value = str(markdown_text or "")
        lower = value.lower()
        if "<table" not in lower or "<td" not in lower:
            return value
        value = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
        value = re.sub(r"</tr\s*>", "\n", value, flags=re.IGNORECASE)
        value = re.sub(r"</t[dh]\s*>", " ", value, flags=re.IGNORECASE)
        value = re.sub(r"<[^>]+>", "", value)
        value = html.unescape(value)
        lines = []
        for line in value.splitlines():
            compact = re.sub(r"\s+", " ", line).strip()
            if compact:
                lines.append(compact)
        return "\n".join(lines).strip()

    result = (result_obj or {}).get("result") or {}
    layouts = result.get("layoutParsingResults") or []
    texts = []
    for item in layouts:
        md = (((item or {}).get("markdown") or {}).get("text")) or ""
        if md:
            texts.append(_flatten_html_table(md))
    return "\n\n".join(texts).strip()


def _sniff_image_ext(raw_bytes):
    """按文件头判断真实格式,不看文件名。"""
    b = raw_bytes or b""
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if b[:2] == b"BM":
        return "bmp"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    return ""


def _ensure_jpeg_bytes(raw_bytes):
    """
    把任意图片字节转成真正的 JPEG。

    为什么需要:AiStudio 上传写死了 ("ocr.jpg", image/jpeg),但传进来的字节
    可能是 PNG/WebP/GIF——接口按真实内容校验,于是报
    `HTTP 400 code 10004 文件格式不支持` 或 `422`。
    实测 2026-07-26 一天内 780+ 次 failed_queue 调用全是这个错,
    每次都白跑一趟并计入配额。

    转换失败(没 cv2 等)时原样返回,不阻断调用。
    """
    ext = _sniff_image_ext(raw_bytes)
    if ext == "jpg":
        return raw_bytes, "jpg"
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        img = cv2.imdecode(np.frombuffer(raw_bytes, dtype="uint8"), cv2.IMREAD_COLOR)
        if img is None:
            return raw_bytes, ext or "unknown"
        ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            return raw_bytes, ext or "unknown"
        return enc.tobytes(), f"{ext or 'unknown'}->jpg"
    except Exception:
        return raw_bytes, ext or "unknown"


def _call_aistudio_ocr_bytes(raw_bytes, timeout_sec, pages=1):
    token = _get_aistudio_api_token()
    headers = {"Authorization": f"bearer {token}"}
    payload = {
        "model": AISTUDIO_OCR_MODEL,
        "optionalPayload": json.dumps({
            "useDocOrientationClassify": False,
            "useDocUnwarping": False,
            "useChartRecognition": False,
        }, ensure_ascii=False),
    }
    reserved_pages = _reserve_aistudio_pages(pages)
    success = False
    try:
        jpeg_bytes, fmt_note = _ensure_jpeg_bytes(raw_bytes)
        if fmt_note != "jpg":
            _ocr_log(f"[aistudio] normalized upload format {fmt_note}", "INFO", None)
        files = {"file": ("ocr.jpg", jpeg_bytes, "image/jpeg")}
        response = requests.post(AISTUDIO_OCR_JOB_URL, headers=headers, data=payload, files=files, timeout=timeout_sec)
        if response.status_code != 200:
            raise RuntimeError(f"aistudio HTTP {response.status_code}: {_utf8_text(response)[:300]}")
        data = response.json().get("data") or {}
        job_id = data.get("jobId")
        if not job_id:
            raise RuntimeError(f"aistudio missing jobId: {_utf8_text(response)[:300]}")
        deadline = _time.time() + timeout_sec
        jsonl_url = None
        while _time.time() < deadline:
            job_result = requests.get(f"{AISTUDIO_OCR_JOB_URL}/{job_id}", headers=headers, timeout=min(60, timeout_sec))
            if job_result.status_code != 200:
                raise RuntimeError(f"aistudio poll HTTP {job_result.status_code}: {_utf8_text(job_result)[:300]}")
            job_data = job_result.json().get("data") or {}
            state = str(job_data.get("state") or "")
            if state == "done":
                jsonl_url = ((job_data.get("resultUrl") or {}).get("jsonUrl"))
                break
            if state == "failed":
                raise RuntimeError(f"aistudio failed: {job_data.get('errorMsg')}")
            _time.sleep(max(0.5, AISTUDIO_OCR_POLL_SEC))
        if not jsonl_url:
            raise requests.exceptions.Timeout(f"aistudio timeout>{timeout_sec}s")
        result_resp = requests.get(jsonl_url, timeout=timeout_sec)
        if result_resp.status_code != 200:
            raise RuntimeError(f"aistudio result HTTP {result_resp.status_code}: {_utf8_text(result_resp)[:300]}")
        lines = [line.strip() for line in _utf8_text(result_resp).splitlines() if line.strip()]
        text_parts = []
        for line in lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            page_text = _extract_aistudio_markdown_text(obj)
            if page_text:
                text_parts.append(page_text)
        success = True
        return "\n\n".join(text_parts).strip(), "done", reserved_pages
    finally:
        _reconcile_aistudio_pages(reserved_pages, success=success)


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


def _looks_like_rank_count_cell(value):
    return bool(re.fullmatch(r"\d{1,3}", str(value or "").strip()))


def _looks_like_rank_amount_cell(value):
    return bool(re.fullmatch(r"[+-]?\d+(?:\.\d+)?", str(value or "").strip()))


def _looks_like_compare_metric_cell(value):
    s = str(value or "").strip()
    if not s:
        return False
    return bool(re.fullmatch(r"\$?\d+(?:\.\d+)?(?:%|bn|\+)?", s, re.IGNORECASE))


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


def _normalize_vertical_rank_table(lines):
    """Repair OCR that emits grouped rank tables column-by-column."""
    if len(lines) < 12:
        return lines

    group_labels = {"前五名", "后五名", "前十名", "后十名"}
    first_group_idx = None
    for idx, line in enumerate(lines):
        if line in group_labels:
            first_group_idx = idx
            break
    if first_group_idx is None:
        return lines

    rebuilt = list(lines[:first_group_idx])
    idx = first_group_idx
    total_rows = 0

    while idx < len(lines):
        label = lines[idx]
        if label not in group_labels:
            return lines
        rebuilt.append(label)
        idx += 1

        group_rows = 0
        while idx + 3 < len(lines):
            if lines[idx] in group_labels:
                break
            name, count, amount, pct = lines[idx:idx + 4]
            if not (
                bool(str(name or "").strip())
                and _looks_like_rank_count_cell(count)
                and _looks_like_rank_amount_cell(amount)
                and _is_stock_pct_cell(pct)
            ):
                break
            rebuilt.append(f"{name} {count} {amount} {pct}")
            total_rows += 1
            group_rows += 1
            idx += 4

        if group_rows == 0:
            return lines
        if idx < len(lines) and lines[idx] not in group_labels:
            rebuilt.extend(lines[idx:])
            break

    if total_rows < 4:
        return lines
    return rebuilt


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


def _normalize_vertical_compare_table(lines):
    """Repair OCR that emits comparison-table labels column-by-column."""
    if len(lines) < 10:
        return lines

    labels = {"jpme", "pme", "cons", "survey", "buyside"}
    rebuilt = []
    idx = 0
    changed = False

    while idx < len(lines):
        label = str(lines[idx] or "").strip()
        label_norm = label.lower()
        if label_norm not in labels:
            rebuilt.append(lines[idx])
            idx += 1
            continue

        values = []
        probe = idx + 1
        while probe < len(lines):
            current = str(lines[probe] or "").strip()
            current_norm = current.lower()
            if current_norm in labels:
                break
            if "guidance vs" in current_norm:
                break
            if not _looks_like_compare_metric_cell(current):
                break
            values.append(current)
            probe += 1

        if not values:
            rebuilt.append(lines[idx])
            idx += 1
            continue

        rebuilt.append(" ".join([label] + values))
        idx = probe
        changed = True

    if not changed:
        return lines
    return rebuilt


_OCR_META_PREFIX_PATTERNS = (
    re.compile(r"^\s*\u6211\u6ce8\u610f\u5230\u60a8\u8981\u6c42[^\n]*(?:\n|$)", re.MULTILINE),
    re.compile(r"^\s*\u6211\u9700\u8981\u8bf4\u660e\u7684\u662f[^\n]*(?:\n|$)", re.MULTILINE),
    re.compile(r"^\s*\u6211\u9700\u8981\u8bda\u5b9e\u5730\u544a\u77e5\u60a8\u8fd9\u4e2a\u60c5\u51b5[^\n]*(?:\n|$)", re.MULTILINE),
    re.compile(r"^\s*\u6839\u636e\u60a8\u63d0\u4f9b\u7684\u6587\u672c[^\n]*(?:\n|$)", re.MULTILINE),
    re.compile(r"^\s*(?:\u4ee5\u4e0b\u662f\u5b8c\u6574\u5185\u5bb9|\u4ee5\u4e0b\u662f\u56fe\u7247\u4e2d\u7684\u6587\u5b57\u5185\u5bb9)[\uff1a:]\s*", re.MULTILINE),
)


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
    for pattern in _OCR_META_PREFIX_PATTERNS:
        text = pattern.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned_blocks = []
    for block in re.split(r"\n[ \t]*\n+", text):
        lines = [line.strip() for line in block.split("\n")]
        lines = [line for line in lines if line]
        if not lines:
            continue
        lines = _normalize_vertical_rank_table(lines)
        lines = _normalize_vertical_stock_table(lines)
        lines = _normalize_vertical_compare_table(lines)
        cleaned = _collapse_repeated_lines("\n".join(lines))
        if cleaned:
            cleaned_blocks.append(cleaned)
    return "\n\n".join(cleaned_blocks).strip()


OCR_SILICONFLOW_PAUSE_SEC = int(os.environ.get("OCR_SILICONFLOW_PAUSE_SEC", "120"))
OCR_SILICONFLOW_429_PAUSE_SEC = int(os.environ.get("OCR_SILICONFLOW_429_PAUSE_SEC", "60"))
OCR_SILICONFLOW_BREAKER_THRESHOLD = int(os.environ.get("OCR_SILICONFLOW_BREAKER_THRESHOLD", "3"))
OCR_SILICONFLOW_BREAKER_WINDOW_SEC = int(os.environ.get("OCR_SILICONFLOW_BREAKER_WINDOW_SEC", "30"))


def _siliconflow_pause_state_file(account_id="default"):
    return STATE_DIR / f"siliconflow_ocr_pause_state.{_normalize_sf_account_id(account_id)}.json"


def _siliconflow_breaker_state_file(account_id="default"):
    return STATE_DIR / f"siliconflow_ocr_breaker_state.{_normalize_sf_account_id(account_id)}.json"


def _read_siliconflow_breaker_state(account_id="default"):
    try:
        data = json.loads(_siliconflow_breaker_state_file(account_id).read_text(encoding="utf-8-sig"))
        return int(data.get("count") or 0), float(data.get("lastErrorTs") or 0), data.get("reason")
    except Exception:
        return 0, 0.0, None


def _write_siliconflow_breaker_state(count, last_error_ts, reason, account_id="default"):
    path = _siliconflow_breaker_state_file(account_id)
    tmp = path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps({
            "count": int(count or 0),
            "lastErrorTs": float(last_error_ts or 0),
            "lastErrorIso": datetime.datetime.fromtimestamp(last_error_ts).isoformat() if last_error_ts else None,
            "reason": str(reason) if reason else None,
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _reset_siliconflow_breaker(account_id="default"):
    path = _siliconflow_breaker_state_file(account_id)
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass


def _register_siliconflow_breaker_error(reason, account_id="default"):
    now = _time.time()
    with _provider_state_lock:
        count, last_error_ts, _ = _read_siliconflow_breaker_state(account_id)
        if (now - last_error_ts) > OCR_SILICONFLOW_BREAKER_WINDOW_SEC:
            count = 0
        count += 1
        _write_siliconflow_breaker_state(count, now, reason, account_id)
        should_pause = count >= max(1, OCR_SILICONFLOW_BREAKER_THRESHOLD)
        if should_pause:
            _reset_siliconflow_breaker(account_id)
    if should_pause:
        _pause_siliconflow(reason, account_id=account_id)
        return True, count
    return False, count


def _read_siliconflow_pause_state(account_id="default"):
    try:
        data = json.loads(_siliconflow_pause_state_file(account_id).read_text(encoding="utf-8-sig"))
        return float(data.get("pauseUntilTs") or 0), data.get("reason")
    except Exception:
        return 0.0, None


def _write_siliconflow_pause_state(until_ts, reason, account_id="default"):
    path = _siliconflow_pause_state_file(account_id)
    tmp = path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps({
            "pauseUntilTs": until_ts,
            "pauseUntilIso": datetime.datetime.fromtimestamp(until_ts).isoformat(),
            "reason": str(reason),
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _pause_siliconflow(reason, pause_sec=None, account_id="default"):
    account_id = _normalize_sf_account_id(account_id)
    pause_sec = pause_sec or OCR_SILICONFLOW_PAUSE_SEC
    with _provider_state_lock:
        until = _time.time() + pause_sec
        old_until = float(_siliconflow_pause_until_by_account.get(account_id) or 0.0)
        if until > old_until:
            _siliconflow_pause_until_by_account[account_id] = until
            _siliconflow_pause_reason_by_account[account_id] = str(reason)
            _write_siliconflow_pause_state(until, reason, account_id)
    return pause_sec


def _siliconflow_pause_remaining(account_id="default"):
    account_id = _normalize_sf_account_id(account_id)
    with _provider_state_lock:
        file_until, file_reason = _read_siliconflow_pause_state(account_id)
        mem_until = float(_siliconflow_pause_until_by_account.get(account_id) or 0.0)
        mem_reason = _siliconflow_pause_reason_by_account.get(account_id)
        if file_until > mem_until:
            until, reason = file_until, file_reason
        else:
            until, reason = mem_until, mem_reason
        return max(0, int(until - _time.time())), reason


def _is_siliconflow_breaker_error(exc):
    msg = str(exc).lower()
    return ("http 429" in msg or "http 5" in msg or "too many requests" in msg
            or "service unavailable" in msg or "bad gateway" in msg)


def _is_siliconflow_rate_limit_error(exc):
    msg = str(exc).lower()
    return ("http 429" in msg or "rate limiting" in msg or "too many requests" in msg
            or "tpm limit reached" in msg or "rpm limit reached" in msg)


OCR_PROMPT = (
    "严格执行以下要求："
    "1.只输出图片中可见的原始文字，一字不改，不做任何润色；"
    "2.必须保留图片中所有的可见内容，包括回复头（如『回复 @xxx：』）、"
    "分隔线（如 ---、===、连续 5 个及以上 - 或 =）、空行、换行结构；"
    "3.不添加任何前缀说明；"
    "4.不翻译、不解释、不总结；"
    "5.忽略所有红色/黑色水印文字、二维码提示、引流微信号等明显非正文噪声；"
    "6.链接、网址(http/https 开头)必须原样抄下来，一个字符都不能改、不能省略；"
    "7.若图片中无文字则输出空字符串。"
)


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
    left, top, right, bottom = box
    if right <= left or bottom <= top:
        return None, None
    backend = image.get("backend") if isinstance(image, dict) else "cv2"
    if backend == "cv2":
        try:
            import cv2
        except Exception:
            return None, None
        crop = image["image"][top:bottom, left:right]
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

    pil_image = image["image"]
    crop = pil_image.crop((left, top, right, bottom))
    if crop.width <= 0 or crop.height <= 0:
        return None, None
    if scale > 1.01:
        new_size = (max(1, int(crop.width * scale)), max(1, int(crop.height * scale)))
        from PIL import Image
        resampling = getattr(Image, "Resampling", Image)
        crop = crop.resize(new_size, resample=resampling.LANCZOS)
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    buf = io.BytesIO()
    crop.save(buf, format="JPEG", quality=90)
    raw = buf.getvalue()
    return base64.b64encode(raw).decode("ascii"), (crop.width, crop.height, len(raw))


def _decode_long_image(b64_data):
    raw = base64.b64decode(b64_data, validate=False)
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(raw, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError("OpenCV failed to decode image for long split")
        h, w = image.shape[:2]
        return {
            "backend": "cv2",
            "image": image,
            "width": w,
            "height": h,
        }
    except Exception as cv_exc:
        try:
            from PIL import Image
            with Image.open(io.BytesIO(raw)) as decoded:
                image = decoded.convert("RGB")
            return {
                "backend": "pil",
                "image": image,
                "width": image.width,
                "height": image.height,
            }
        except Exception as pil_exc:
            raise RuntimeError(
                f"long split decode failed (cv2={cv_exc}; pil={pil_exc})"
            ) from pil_exc


def _iter_long_image_segments(b64_data):
    image = _decode_long_image(b64_data)
    w = int(image.get("width") or 0)
    h = int(image.get("height") or 0)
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
            if not (strong_exact or strong_fuzzy):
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
    if overlap["similarity"] < 0.95:
        return None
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
    segment_outputs = sorted(
        segment_outputs,
        key=lambda item: (
            tuple(int(part) for part in re.findall(r"\d+", str(item.get("index") or ""))) or (0,),
            int((item.get("box") or (0, 0, 0, 0))[1]),
            int((item.get("box") or (0, 0, 0, 0))[0]),
        ),
    )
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
                if abs(probe - idx) <= 2 and (len(other_norm) - len(current_norm)) >= 8 and other_quality >= current_quality:
                    drop = True
                    break
            similarity = _boundary_similarity(text, other)
            if similarity >= 0.98 and abs(probe - idx) <= 2 and other_quality >= current_quality:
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
    segment_outputs_by_index = _load_long_split_progress(image_key, img_hash, w, h, len(segments))
    _ocr_event(base_event(stage="preprocess", provider="long_split", status="split",
                          segments=len(segments), dimensions=f"{w}x{h}"))
    _ocr_log(
        f"[msg_id={message_id}] long image split dim={w}x{h} segments={len(segments)} "
        f"seg_height={OCR_LONG_SPLIT_SEG_HEIGHT} overlap={OCR_LONG_SPLIT_OVERLAP}",
        task_tid=task_tid,
    )
    if segment_outputs_by_index:
        _ocr_log(
            f"[msg_id={message_id}] long image resume hit {len(segment_outputs_by_index)}/{len(segments)} segment(s)",
            task_tid=task_tid,
        )
    success_segments = len(segment_outputs_by_index)
    try:
        for idx, (seg_b64, box, meta) in enumerate(segments, 1):
            idx_tag = f"seg{idx}"
            if idx_tag in segment_outputs_by_index:
                _ocr_event(base_event(stage="preprocess", provider="long_split", status="resume",
                                      segment_index=idx_tag, segment_box=list(box)))
                continue
            seg_parts = _ocr_long_segment_with_retry(
                image,
                box,
                idx_tag,
                message_id,
                task_tid,
                ctx,
                base_event,
                image_key,
                depth=0,
            )
            if seg_parts:
                seg_text = _merge_segment_texts(seg_parts)
                if seg_text:
                    success_segments += 1
                    segment_outputs_by_index[idx_tag] = {
                        "index": idx_tag,
                        "box": box,
                        "text": seg_text,
                    }
                    _save_long_split_progress(
                        image_key, img_hash, w, h, len(segments), segment_outputs_by_index
                    )
    except _LongSplitRetryLater as exc:
        ctx["long_split_deferred"] = True
        _ocr_event(base_event(stage="preprocess", provider="long_split", status="deferred",
                              segments=len(segments), success_segments=success_segments,
                              fallback_reason=f"segment_retry_later:{exc.segment_index}"))
        _ocr_log(f"[msg_id={message_id}] long image deferred for retry at {exc.segment_index} "
                 f"success_segments={success_segments}/{len(segments)}",
                 "WARN", task_tid)
        return None
    segment_outputs = [
        segment_outputs_by_index[f"seg{idx}"]
        for idx in range(1, len(segments) + 1)
        if f"seg{idx}" in segment_outputs_by_index
    ]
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
    _clear_long_split_progress(image_key, img_hash)
    _ocr_event(base_event(stage="preprocess", provider="long_split", status="success",
                          segments=len(segments), success_segments=success_segments,
                          output_len=len(merged),
                          text_preview=merged[:200]))
    return merged


def _call_aistudio_ocr(raw_bytes, message_id, task_tid, base_event, reason, reserved_pages=1, stage="fallback"):
    _ocr_event(base_event(stage=stage, provider="aistudio", model=AISTUDIO_OCR_MODEL,
                          status="start", fallback_reason=reason))
    t0 = _time.perf_counter()
    try:
        text, finish_reason, billed_pages = _call_aistudio_ocr_bytes(
            raw_bytes,
            OCR_TIMEOUT_SEC,
            pages=reserved_pages,
        )
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        cleaned = _clean_ocr_text(text)
        verdict = _classify_ocr_text(cleaned)
        if verdict == "good":
            _increment_llm_count()
            _ocr_event(base_event(stage=stage, provider="aistudio", model=AISTUDIO_OCR_MODEL,
                                  latency_ms=latency_ms, status="success", verdict=verdict,
                                  finish_reason=finish_reason, billed_pages=billed_pages,
                                  output_len=len(cleaned), text_preview=cleaned[:200],
                                  fallback_reason=reason))
            return cleaned
        if verdict == "empty":
            _ocr_event(base_event(stage=stage, provider="aistudio", model=AISTUDIO_OCR_MODEL,
                                  latency_ms=latency_ms, status="no_text", verdict=verdict,
                                  finish_reason=finish_reason, billed_pages=billed_pages,
                                  output_len=0, fallback_reason=reason))
            return NO_TEXT
        _ocr_event(base_event(stage=stage, provider="aistudio", model=AISTUDIO_OCR_MODEL,
                              latency_ms=latency_ms, status="reject", verdict=verdict,
                              finish_reason=finish_reason, billed_pages=billed_pages,
                              output_len=len(cleaned), text_preview=cleaned[:200],
                              fallback_reason=reason))
        return None
    except requests.exceptions.Timeout:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        _ocr_event(base_event(stage=stage, provider="aistudio", model=AISTUDIO_OCR_MODEL,
                              latency_ms=latency_ms, status="timeout",
                              fallback_reason=reason, error_code=f"timeout>{OCR_TIMEOUT_SEC}s"))
        return _OCR_RETRY_LATER
    except Exception as exc:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        _ocr_event(base_event(stage=stage, provider="aistudio", model=AISTUDIO_OCR_MODEL,
                              latency_ms=latency_ms, status="error",
                              fallback_reason=reason, error_code=str(exc)[:200]))
        _ocr_log(f"[msg_id={message_id}] aistudio {stage} failed: {type(exc).__name__}: {exc}",
                 "ERROR", task_tid)
        return _OCR_RETRY_LATER


def _call_aistudio_fallback(raw_bytes, message_id, task_tid, base_event, reason, reserved_pages=1):
    return _call_aistudio_ocr(raw_bytes, message_id, task_tid, base_event, reason, reserved_pages=reserved_pages, stage="fallback")


def _call_aistudio_primary(raw_bytes, message_id, task_tid, base_event, reason, reserved_pages=1):
    return _call_aistudio_ocr(raw_bytes, message_id, task_tid, base_event, reason, reserved_pages=reserved_pages, stage="primary")


def _is_provider_content_rejection(exc) -> bool:
    """供应商的内容安全拒绝（MiniMax: 1026 / sensitive）。

    这类拒绝是**永久性**的：同一张图换时间、换次数再问同一家，结果一样。
    所以它不能和「超时 / 5xx」一样当瞬时错误重试 —— 必须换供应商。
    """
    text = str(exc).lower()
    return "sensitive" in text or "1026" in text


def _call_anytokens_ocr(raw_bytes, message_id, task_tid, base_event, reason, stage="fallback"):
    """Call AnyTokens OpenAI-compatible OCR endpoint as the final fallback."""
    _load_runtime_tunables()
    api_key = _get_anytokens_api_token()
    model = ANYTOKENS_OCR_MODEL
    url = ANYTOKENS_OCR_ENDPOINT
    if not _is_vision_model(model):
        _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                              status="disabled", fallback_reason=reason,
                              error_code="model_not_vision_capable"))
        _ocr_log(f"[msg_id={message_id}] anytokens {stage} refused non-vision model {model}",
                 "WARN", task_tid)
        return None
    if not api_key:
        _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                              status="disabled", fallback_reason=reason,
                              error_code="ANYTOKENS_OCR_API_KEY not configured"))
        return None

    prompt = "??????????????????????????????"
    _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                          status="start", fallback_reason=reason))
    t0 = _time.perf_counter()
    try:
        image_b64 = base64.b64encode(raw_bytes).decode("ascii")
        payload = {
            "model": model,
            "temperature": 0,
            "max_tokens": 4096,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }],
        }
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=ANYTOKENS_OCR_TIMEOUT_SEC,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"anytokens HTTP {resp.status_code}: {resp.text[:300]}")
        j = resp.json()
        choice = (j.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, list):
            text = "".join(
                block.get("text", "") if isinstance(block, dict) else str(block)
                for block in content
            ).strip()
        elif isinstance(content, str):
            text = content.strip()
        else:
            text = str((j.get("data") or {}).get("text") or "").strip()
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        cleaned = _clean_ocr_text(text)
        verdict = _classify_ocr_text(cleaned)
        if verdict == "good":
            _increment_llm_count()
            _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                                  latency_ms=latency_ms, status="success", verdict=verdict,
                                  output_len=len(cleaned), text_preview=cleaned[:200],
                                  fallback_reason=reason))
            _ocr_log(f"[msg_id={message_id}] anytokens {stage} success len={len(cleaned)} "
                     f"time={latency_ms}ms", task_tid=task_tid)
            return cleaned
        if verdict == "empty":
            _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                                  latency_ms=latency_ms, status="no_text", verdict=verdict,
                                  output_len=0, fallback_reason=reason))
            return NO_TEXT
        _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                              latency_ms=latency_ms, status="reject", verdict=verdict,
                              output_len=len(cleaned), text_preview=cleaned[:200],
                              fallback_reason=reason))
        return None
    except requests.exceptions.Timeout:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                              latency_ms=latency_ms, status="timeout",
                              fallback_reason=reason,
                              error_code=f"timeout>{ANYTOKENS_OCR_TIMEOUT_SEC}s"))
        _ocr_log(f"[msg_id={message_id}] anytokens {stage} timeout", "ERROR", task_tid)
        return _OCR_RETRY_LATER
    except Exception as exc:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        detail = f"{type(exc).__name__}: {exc}"
        _ocr_event(base_event(stage=stage, provider="anytokens", model=model,
                              latency_ms=latency_ms, status="error",
                              fallback_reason=reason, error_code=detail[:200]))
        _ocr_log(f"[msg_id={message_id}] anytokens {stage} failed: {detail}",
                 "ERROR", task_tid)
        return _OCR_RETRY_LATER


def _call_minimax_ocr(raw_bytes, message_id, task_tid, base_event, reason, stage="fallback"):
    """调用 MiniMax-M3 OCR（OpenAI 兼容 /v1/chat/completions 接口）"""
    _load_runtime_tunables()
    api_key = MINIMAX_OCR_API_KEY or _get_minimax_api_token()
    url = _resolve_minimax_endpoint(MINIMAX_OCR_ENDPOINT)
    model = MINIMAX_OCR_MODEL
    prompt = (
        "严格执行以下要求："
        "1.只输出图片中可见的原始文字，一字不改，不做任何润色；"
        "2.必须保留图片中所有的可见内容，包括回复头、分隔线、空行、换行结构；"
        "3.不添加任何前缀说明；"
        "4.不翻译、不解释、不总结；"
        "5.忽略所有红色/黑色水印文字、二维码提示、引流微信号等明显非正文噪声；"
        "6.链接、网址(http/https 开头)必须原样抄下来，一个字符都不能改、不能省略；"
        "7.若图片中无文字则输出空字符串。"
    )
    _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                          status="start", fallback_reason=reason))
    t0 = _time.perf_counter()
    try:
        image_b64 = base64.b64encode(raw_bytes).decode("ascii")
        normalized_url = str(url or "").strip().lower()
        uses_messages_api = normalized_url.endswith("/v1/messages")
        if uses_messages_api:
            payload = {
                "model": model,
                "max_tokens": 4096,
                "temperature": 0,
                "thinking": {"type": "disabled"},
                "messages": [{
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": image_b64,
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }],
            }
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
        else:
            payload = {
                "model": model,
                "temperature": 0,
                "max_tokens": 4096,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                    {"type": "text", "text": prompt},
                ]}],
            }
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
        resp = requests.post(url, headers=headers, json=payload,
                             timeout=MINIMAX_OCR_TIMEOUT_SEC)
        if resp.status_code != 200:
            raise RuntimeError(f"minimax HTTP {resp.status_code}: {resp.text[:300]}")
        j = resp.json()
        if uses_messages_api:
            blocks = j.get("content") or []
            if isinstance(blocks, list):
                text = "".join(
                    block.get("text", "")
                    for block in blocks
                    if isinstance(block, dict) and block.get("type") == "text"
                ).strip()
            else:
                text = ""
            finish_reason = j.get("stop_reason")
        else:
            choice = (j.get("choices") or [{}])[0]
            text = (choice.get("message", {}).get("content") or "").strip()
            finish_reason = choice.get("finish_reason")
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        cleaned = _clean_ocr_text(text)
        verdict = _classify_ocr_text(cleaned)
        if verdict == "good":
            _increment_llm_count()
            _reset_minimax_breaker()
            _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                                  latency_ms=latency_ms, status="success", verdict=verdict,
                                  finish_reason=finish_reason,
                                  output_len=len(cleaned), text_preview=cleaned[:200],
                                  fallback_reason=reason))
            _ocr_log(f"[msg_id={message_id}] minimax {stage} success len={len(cleaned)} "
                     f"time={latency_ms}ms", task_tid=task_tid)
            return cleaned
        if verdict == "empty":
            _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                                  latency_ms=latency_ms, status="no_text", verdict=verdict,
                                  output_len=0, fallback_reason=reason))
            return NO_TEXT
        _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                              latency_ms=latency_ms, status="reject", verdict=verdict,
                              output_len=len(cleaned), text_preview=cleaned[:200],
                              fallback_reason=reason))
        return None
    except requests.exceptions.Timeout:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        _register_minimax_error(f"timeout>{MINIMAX_OCR_TIMEOUT_SEC}s")
        _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                              latency_ms=latency_ms, status="timeout",
                              fallback_reason=reason,
                              error_code=f"timeout>{MINIMAX_OCR_TIMEOUT_SEC}s"))
        _ocr_log(f"[msg_id={message_id}] minimax {stage} timeout", "ERROR", task_tid)
        return _OCR_RETRY_LATER
    except Exception as exc:
        latency_ms = int((_time.perf_counter() - t0) * 1000)
        detail = f"{type(exc).__name__}: {exc}"
        # 内容安全拒绝（MiniMax 1026 / sensitive）是**永久性**的：
        # 同一张图再问 minimax 只会再被拒一次，白耗配额。
        # 区别对待 —— 换一家供应商（siliconflow）问，不要回队列反复重试。
        if _is_provider_content_rejection(exc):
            _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                                  latency_ms=latency_ms, status="rejected",
                                  fallback_reason=f"{reason}|provider_rejected_sensitive",
                                  error_code=detail[:200]))
            _ocr_log(f"[msg_id={message_id}] minimax {stage} content-rejected "
                     f"(provider_rejected_sensitive): {detail[:160]}", "WARN", task_tid)
            return _OCR_PROVIDER_REJECTED
        _register_minimax_error(detail)
        _ocr_event(base_event(stage=stage, provider="minimax", model=model,
                              latency_ms=latency_ms, status="error",
                              fallback_reason=reason, error_code=detail[:200]))
        _ocr_log(f"[msg_id={message_id}] minimax {stage} failed: {detail}",
                 "ERROR", task_tid)
        return _OCR_RETRY_LATER


def _fallback_after_primary_failure(b64_data, message_id, task_tid, ctx, base_event,
                                    img_hash, w, h, reason):
    # SiliconFlow(主) 失败后直接走 MiniMax 兜底，跳过 aistudio
    if not _has_minimax_key_source():
        _ocr_event(base_event(stage="fallback", provider="minimax", model=MINIMAX_OCR_MODEL,
                              status="disabled", fallback_reason=reason,
                              error_code="MINIMAX_OCR_API_KEY not configured"))
        return None
    raw = base64.b64decode(b64_data, validate=False)
    return _call_minimax_ocr(raw, message_id, task_tid, base_event, reason, stage="fallback")


def _maybe_remove_watermark_for_ocr(b64_data, msg_tag, image_key, task_tid):
    if _wm is None:
        return b64_data, {}
    try:
        raw = base64.b64decode(b64_data, validate=False)
        keywords = _load_watermark_keywords()

        # ── 快速路径:本地 RapidOCR 精准定位水印行 ─────────────────────────────
        if _wm_locate is not None and getattr(_wm_locate, "WM_OCR_LOCATE", True):
            loc_boxes, loc_stats = _wm_locate.locate_watermark_boxes(raw, keywords, image_key=image_key)
            if loc_boxes:
                cleaned_img, rm_stats = _wm.remove_text_in_boxes(
                    raw, loc_boxes, image_key=image_key, aggressive=True
                ) if hasattr(_wm, "remove_text_in_boxes") else (raw, {"applied": False, "reason": "unavailable"})
                first_box = loc_boxes[0]
                fields = {
                    "wm_detected": True,
                    "wm_reason": f"ocr_locate:{loc_stats.get('reason')};{rm_stats.get('reason')}",
                    "wm_crop_box": first_box.get("crop_box"),
                    "wm_crop_text": first_box.get("text", "")[:80],
                    "wm_keyword": first_box.get("keyword"),
                    "wm_applied": rm_stats.get("applied"),
                    "wm_ms": (loc_stats.get("elapsed_ms") or 0) + (rm_stats.get("elapsed_ms") or 0),
                    "wm_mask_pixels": rm_stats.get("mask_pixels"),
                    "wm_red_ratio": None,
                    "wm_probe_path": "ocr_locate",
                }
                if rm_stats.get("applied"):
                    kw = first_box.get("keyword") or ""
                    _ocr_log(
                        f"{msg_tag} watermark removed via ocr_locate "
                        f"keyword={kw} boxes={loc_stats.get('hit_count')} "
                        f"ms={fields['wm_ms']}",
                        task_tid=task_tid,
                    )
                    return base64.b64encode(cleaned_img).decode("ascii"), fields
                # OCR 定位到了但去除失败,继续走颜色路兜底
                _ocr_log(
                    f"{msg_tag} ocr_locate found kw={first_box.get('keyword')} "
                    f"but remove failed: {rm_stats.get('reason')}, falling back to color path",
                    task_tid=task_tid,
                )

        # ── 原颜色路径:红色 HSV + SiliconFlow 探测 ───────────────────────────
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


def _call_siliconflow_ocr(b64_data, model, timeout_sec, max_tokens=None, account=None):
    """璋冪敤 SiliconFlow OpenAI 鍏煎鎺ュ彛銆傝繑鍥?(text, finish_reason)銆?"""
    account = account or ((_get_siliconflow_accounts() or [None])[0])
    api_key = account["api_key"] if account else _get_siliconflow_api_key()
    url = account.get("url") if account else SILICONFLOW_URL
    headers = {
        "Authorization": f"Bearer {api_key}",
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
    response = requests.post(url, headers=headers, json=payload, timeout=timeout_sec)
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


def _run_siliconflow_primary(
    b64_data,
    message_id,
    task_tid,
    ctx,
    base_event,
    img_hash,
    size_bytes,
    w,
    h,
    channel_name,
    chat_id,
    image_key,
    watermark_fields,
    preferred_account=None,
):
    if not _has_siliconflow_key_source():
        _ocr_event(base_event(
            stage="primary",
            provider="siliconflow",
            status="error",
            error_code="SiliconFlow key not configured",
            fallback_reason="no_siliconflow_key",
        ))
        return None

    sf_pool = _get_siliconflow_account_pool()
    selected_account = None
    try:
        preferred_account_id = None
        if preferred_account:
            preferred_account_id = preferred_account.get("id") or preferred_account.get("name")
        selected_account, sf_pause, _sf_pause_reason = sf_pool.acquire_account(
            OCR_SF_TOKEN_RESERVE,
            preferred_account_id=preferred_account_id,
        )
        if not selected_account:
            pause_suffix = f":{sf_pause}s" if sf_pause > 0 else ""
            fallback_reason = f"siliconflow_paused{pause_suffix}" if sf_pause > 0 else "siliconflow_unavailable"
            _ocr_event(base_event(
                stage="primary",
                provider="siliconflow",
                status="paused",
                fallback_reason=fallback_reason,
                account_name=(preferred_account or {}).get("name"),
                **watermark_fields,
            ))
            return _OCR_RETRY_LATER

        account_id = selected_account["id"]
        account_name = selected_account["name"]
        model = _get_siliconflow_ocr_model(selected_account)
        wm_fields = dict(watermark_fields, account_name=account_name)
        try:
            rl_handle, rl_waited = selected_account["rate_limiter"].acquire(OCR_SF_TOKEN_RESERVE)
        except Exception:
            rl_handle, rl_waited = None, 0.0
        if rl_waited > 0.5:
            _ocr_log(
                f"[msg_id={message_id}] siliconflow rate-limit waited {rl_waited:.1f}s account={account_name}",
                task_tid=task_tid,
            )
        sf_tokens = OCR_SF_TOKEN_RESERVE
        t0 = _time.perf_counter()
        try:
            try:
                with _paddle_semaphore:
                    max_tokens = _siliconflow_max_tokens_for_image(model, w, h)
                    text, finish_reason, sf_tokens = _call_siliconflow_ocr(
                        b64_data,
                        model,
                        OCR_PRIMARY_TIMEOUT_SEC,
                        max_tokens=max_tokens,
                        account=selected_account,
                    )
            finally:
                try:
                    selected_account["rate_limiter"].reconcile(rl_handle, sf_tokens)
                except Exception:
                    pass
            latency_ms = int((_time.perf_counter() - t0) * 1000)
            cleaned = _clean_ocr_text(text)
            verdict = _classify_ocr_text(cleaned)
            truncated = finish_reason == "length"
            _reset_siliconflow_breaker(account_id)
            if verdict == "good" and not truncated:
                _cache_put(img_hash, cleaned, "siliconflow", model)
                _ocr_event(base_event(
                    stage="primary",
                    provider="siliconflow",
                    model=model,
                    prompt_version=PROMPT_VERSION_SILICONFLOW,
                    latency_ms=latency_ms,
                    status="success",
                    verdict=verdict,
                    finish_reason=finish_reason,
                    output_len=len(cleaned),
                    text_preview=cleaned[:200],
                    **wm_fields,
                ))
                _ocr_log(
                    f"[msg_id={message_id}] success provider=siliconflow model={model} account={account_name} "
                    f"len={len(cleaned)} time={latency_ms}ms",
                    task_tid=task_tid,
                )
                return cleaned
            if verdict == "loop" and not truncated:
                _ocr_event(base_event(
                    stage="primary",
                    provider="siliconflow",
                    model=model,
                    prompt_version=PROMPT_VERSION_SILICONFLOW,
                    latency_ms=latency_ms,
                    status="reject",
                    verdict=verdict,
                    finish_reason=finish_reason,
                    fallback_reason="loop_rejected",
                    output_len=len(cleaned),
                    text_preview=cleaned[:200],
                    **wm_fields,
                ))
                return None

            fallback_reason = "truncated" if truncated else verdict
            if truncated and ctx.get("long_split_segment") and ctx.get("long_split_retry_truncate"):
                _ocr_event(base_event(
                    stage="primary",
                    provider="siliconflow",
                    model=model,
                    prompt_version=PROMPT_VERSION_SILICONFLOW,
                    latency_ms=latency_ms,
                    status="retry_split",
                    verdict=verdict,
                    finish_reason=finish_reason,
                    fallback_reason="truncated_retry_split",
                    output_len=len(cleaned),
                    text_preview=cleaned[:200],
                    **wm_fields,
                ))
                _ocr_log(
                    f"[msg_id={message_id}] primary truncated -> retry smaller split account={account_name}",
                    "WARN",
                    task_tid,
                )
                return _LONG_SPLIT_TRUNCATED
            if verdict == "empty" and not truncated and not OCR_PRIMARY_EMPTY_FALLBACK:
                _ocr_event(base_event(
                    stage="primary",
                    provider="siliconflow",
                    model=model,
                    prompt_version=PROMPT_VERSION_SILICONFLOW,
                    latency_ms=latency_ms,
                    status="no_text",
                    verdict=verdict,
                    finish_reason=finish_reason,
                    output_len=0,
                    drop_reason="paddle_empty_no_fallback",
                    **wm_fields,
                ))
                _ocr_log(
                    f"[msg_id={message_id}] DROP no_text reason=paddle_empty_no_fallback "
                    f"channel={channel_name} channel_uuid={ctx.get('channel_uuid')} "
                    f"chat={chat_id} image_key={image_key} account={account_name} "
                    f"size={size_bytes} dim={w}x{h} time={latency_ms}ms",
                    "WARN",
                    task_tid,
                )
                return NO_TEXT
            _ocr_event(base_event(
                stage="primary",
                provider="siliconflow",
                model=model,
                prompt_version=PROMPT_VERSION_SILICONFLOW,
                latency_ms=latency_ms,
                status="reject",
                verdict=verdict,
                finish_reason=finish_reason,
                fallback_reason=fallback_reason,
                output_len=len(cleaned),
                text_preview=cleaned[:200],
                **wm_fields,
            ))
            return None
        except requests.exceptions.Timeout:
            latency_ms = int((_time.perf_counter() - t0) * 1000)
            _reset_siliconflow_breaker(account_id)
            _ocr_event(base_event(
                stage="primary",
                provider="siliconflow",
                model=model,
                prompt_version=PROMPT_VERSION_SILICONFLOW,
                latency_ms=latency_ms,
                status="timeout",
                fallback_reason=f"timeout>{OCR_PRIMARY_TIMEOUT_SEC}s",
                **wm_fields,
            ))
            return _OCR_RETRY_LATER
        except Exception as exc:
            latency_ms = int((_time.perf_counter() - t0) * 1000)
            fallback_reason = f"error:{type(exc).__name__}"
            if _is_siliconflow_rate_limit_error(exc):
                _reset_siliconflow_breaker(account_id)
                _pause_siliconflow(str(exc), pause_sec=OCR_SILICONFLOW_429_PAUSE_SEC, account_id=account_id)
                _ocr_log(
                    f"[msg_id={message_id}] siliconflow 429 cooldown armed {OCR_SILICONFLOW_429_PAUSE_SEC}s "
                    f"account={account_name}",
                    "WARN",
                    task_tid,
                )
                _ocr_event(base_event(
                    stage="primary",
                    provider="siliconflow",
                    model=model,
                    prompt_version=PROMPT_VERSION_SILICONFLOW,
                    latency_ms=latency_ms,
                    status="paused",
                    error_code=str(exc)[:200],
                    fallback_reason="rate_limited_requeue",
                    **wm_fields,
                ))
                return _OCR_RETRY_LATER
            if _is_siliconflow_breaker_error(exc):
                breaker_paused, breaker_count = _register_siliconflow_breaker_error(str(exc), account_id)
                if breaker_paused:
                    _ocr_log(
                        f"[msg_id={message_id}] siliconflow breaker pause armed streak={breaker_count} "
                        f"window={OCR_SILICONFLOW_BREAKER_WINDOW_SEC}s account={account_name}",
                        "WARN",
                        task_tid,
                    )
            else:
                _reset_siliconflow_breaker(account_id)
            _ocr_event(base_event(
                stage="primary",
                provider="siliconflow",
                model=model,
                prompt_version=PROMPT_VERSION_SILICONFLOW,
                latency_ms=latency_ms,
                status="error",
                error_code=str(exc)[:200],
                fallback_reason=fallback_reason,
                **wm_fields,
            ))
            return _OCR_RETRY_LATER
    finally:
        if selected_account:
            sf_pool.release_account(selected_account["id"])


def _run_aistudio_primary(raw_bytes, message_id, task_tid, base_event, reason):
    with _aistudio_semaphore:
        return _call_aistudio_primary(raw_bytes, message_id, task_tid, base_event, reason, reserved_pages=1)


def _run_minimax_primary(raw_bytes, message_id, task_tid, base_event, reason):
    with _minimax_semaphore:
        return _call_minimax_ocr(raw_bytes, message_id, task_tid, base_event, reason, stage="primary")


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
    watermark_fields = {}
    if sf_available:
        b64_data, watermark_fields = _maybe_remove_watermark_for_ocr(b64_data, msg_tag, image_key, task_tid)

    provider_order = _resolve_primary_provider_order(img_hash, message_id=message_id, ctx=ctx)
    if not provider_order:
        raw = None
        try:
            raw = base64.b64decode(b64_data, validate=False)
        except Exception as exc:
            _ocr_log(f"{msg_tag} image decode failed: {exc}", "ERROR", task_tid)
            return (message_id, None)
        fallback_text = _call_anytokens_ocr(
            raw, message_id, task_tid, base_event, "no_primary_provider", stage="fallback"
        )
        if fallback_text not in (None, _OCR_RETRY_LATER, NO_TEXT):
            return (message_id, fallback_text)
        if fallback_text == NO_TEXT:
            return (message_id, NO_TEXT)
        return (message_id, _OCR_RETRY_LATER if fallback_text == _OCR_RETRY_LATER else None)

    if len(provider_order) > 1:
        _ocr_log(f"{msg_tag} primary provider order={' > '.join(provider_order)}", task_tid=task_tid)

    raw_bytes = None
    decode_failed = False
    saw_retry_later = False
    sf_family_rejected = False

    def _get_raw_bytes():
        nonlocal raw_bytes, decode_failed
        if raw_bytes is None and not decode_failed:
            try:
                raw_bytes = base64.b64decode(b64_data, validate=False)
            except Exception as exc:
                decode_failed = True
                _ocr_log(f"{msg_tag} image decode failed: {exc}", "ERROR", task_tid)
        return raw_bytes

    # 供应商顺序会被「供应商拒绝」改写：minimax 判了内容敏感的图，
    # 后面就优先问 siliconflow —— 同一张图再问 minimax 只会再被拒一次。
    # （2026-11-30：6 张图在 3 天里被 minimax 拒了 64 次，其中 2 张至今 pending。）
    pending_providers = list(provider_order)
    while pending_providers:
        provider = pending_providers.pop(0)
        preferred_sf_account = _find_siliconflow_account(provider)
        if sf_family_rejected and preferred_sf_account is not None:
            continue
        if preferred_sf_account is not None:
            text = _run_siliconflow_primary(
                b64_data,
                message_id,
                task_tid,
                ctx,
                base_event,
                img_hash,
                size_bytes,
                w,
                h,
                channel_name,
                chat_id,
                image_key,
                watermark_fields,
                preferred_account=preferred_sf_account,
            )
        elif provider == "aistudio":
            raw = _get_raw_bytes()
            if raw is None:
                return (message_id, None)
            text = _run_aistudio_primary(raw, message_id, task_tid, base_event, "parallel_primary:aistudio")
        elif provider == "minimax":
            raw = _get_raw_bytes()
            if raw is None:
                return (message_id, None)
            text = _run_minimax_primary(raw, message_id, task_tid, base_event, "parallel_primary:minimax")
        else:
            continue

        if text == _LONG_SPLIT_TRUNCATED:
            return (message_id, text)
        if text == _OCR_PROVIDER_REJECTED:
            # 换供应商：把 siliconflow 槽位提到最前，并记下为什么换。
            # 不设 saw_retry_later —— 这个供应商已经明确拒绝过它了，
            # 回到队列只会再问同一家。
            sf_slots = [p for p in pending_providers if _find_siliconflow_account(p) is not None]
            if sf_slots:
                pending_providers = sf_slots + [p for p in pending_providers if p not in sf_slots]
            _ocr_log(f"{msg_tag} provider switch {provider} -> "
                     f"{'siliconflow' if sf_slots else 'next available'} "
                     f"reason=provider_rejected_sensitive", task_tid=task_tid)
            _ocr_event(base_event(stage="provider_switch", provider=provider,
                                  status="switched", fallback_reason="provider_rejected_sensitive",
                                  error_code=f"{provider}->{'siliconflow' if sf_slots else 'next'}"))
            continue
        if text not in (None, _OCR_RETRY_LATER):
            return (message_id, text)
        if text == _OCR_RETRY_LATER:
            saw_retry_later = True
            continue
        if preferred_sf_account is not None:
            sf_family_rejected = True
            _ocr_log(
                f"{msg_tag} siliconflow rejected/truncated on {provider}; skipping remaining siliconflow slots",
                task_tid=task_tid,
            )

    raw = _get_raw_bytes()
    if raw is not None:
        fallback_text = _call_anytokens_ocr(
            raw, message_id, task_tid, base_event, "all_primary_providers_failed", stage="fallback"
        )
        if fallback_text not in (None, _OCR_RETRY_LATER, NO_TEXT):
            return (message_id, fallback_text)
        if fallback_text == NO_TEXT:
            return (message_id, NO_TEXT)
        if fallback_text == _OCR_RETRY_LATER:
            saw_retry_later = True

    if saw_retry_later:
        return (message_id, _OCR_RETRY_LATER)
    return (message_id, None)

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


def _ocr_one_minimax_only(args, task_tid=None, ctx=None):
    """Deferred failed-queue OCR pass that only uses MiniMax as the terminal lane."""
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
        _ocr_log(f"{msg_tag} failed_queue image load failed: {exc}", "ERROR", task_tid)
        return (message_id, None)

    img_hash = _image_sha256(b64_data)
    size_bytes, w, h = _image_meta(b64_data)

    def base_event(**extra):
        ev = {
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
        }
        ev.update(extra)
        return ev

    try:
        raw = base64.b64decode(b64_data, validate=False)
    except Exception as exc:
        _ocr_log(f"{msg_tag} failed_queue decode failed: {exc}", "ERROR", task_tid)
        return (message_id, None)

    if not _has_minimax_key_source():
        text = _call_anytokens_ocr(
            raw,
            message_id,
            task_tid,
            base_event,
            "failed_queue_minimax_missing",
            stage="failed_queue",
        )
        return (message_id, text)

    text = _call_minimax_ocr(
        raw,
        message_id,
        task_tid,
        base_event,
        "failed_queue_minimax_only",
        stage="failed_queue",
    )
    if text in (None, _OCR_RETRY_LATER):
        text = _call_anytokens_ocr(
            raw,
            message_id,
            task_tid,
            base_event,
            "failed_queue_minimax_failed",
            stage="failed_queue",
        )
    return (message_id, text)


def ocr_minimax_only_batch(items, max_workers=None, task_tid=None, contexts=None):
    """Batch MiniMax-only OCR used as the terminal failed queue."""
    if not items:
        return []
    if contexts is None:
        contexts = [None] * len(items)
    workers = max(1, min(max_workers or OCR_MAX_WORKERS, 4))
    results = [None] * len(items)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_ocr_one_minimax_only, item, task_tid, contexts[idx]): idx
            for idx, item in enumerate(items)
        }
        for future in concurrent.futures.as_completed(futures):
            idx = futures[future]
            try:
                _, text = future.result()
                results[idx] = text
            except Exception:
                results[idx] = None
    return results


def _ocr_one_aistudio_only(args, task_tid=None, ctx=None):
    return _ocr_one_minimax_only(args, task_tid=task_tid, ctx=ctx)


def ocr_aistudio_only_batch(items, max_workers=None, task_tid=None, contexts=None):
    return ocr_minimax_only_batch(items, max_workers=max_workers, task_tid=task_tid, contexts=contexts)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        msg_id = sys.argv[2] if len(sys.argv) > 2 else None
        print(ocr(sys.argv[1], message_id=msg_id))
