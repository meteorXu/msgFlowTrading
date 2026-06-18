"""
ocr_engine.py - 图片 OCR 引擎(双路由 + 兜底 + 熔断 + 缓存 + 结构化日志)

路由策略:
- 主路(primary,attempts==0):SiliconFlow PaddleOCR-VL-1.5,5s 业务超时 + 质量门控。
- 兜底(fallback,attempts>=1 或主路触发兜底):MiniMax-M2.7,只兜底、不重试 Paddle。
- 触发兜底的条件:超时(>5s)、空结果、重复循环幻觉(LOOP)、接口异常、结果截断。
- 预判跳过:超大图/超长图/慢 channel 直接跳过 Paddle 走 MiniMax,省一轮等待。

可靠性:
- MiniMax 额度熔断:命中 2056/1033 后全局暂停,按 reset 时间/5h 窗口/日切恢复。
- SiliconFlow 轻量熔断:连续 5xx/429 后短暂暂停。
- 内容哈希缓存:同图(image_key 变了也认内容)不重复 OCR。
- 每次尝试写结构化事件日志 logs/ocr_events_YYYY-MM-DD.jsonl,便于排查与回放。

缺 SiliconFlow key 时自动安全回退到 MiniMax 单路(与历史行为一致)。
"""

import base64
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import sys
import threading
import time as _time
import traceback
from pathlib import Path

import requests

try:
    import wm_remove as _wm  # OpenCV 去红水印(仅小聊天图;缺 cv2 时下方自动降级)
except Exception:
    _wm = None

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
LOG_DIR = BASE_DIR / "logs"
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
OCR_MAX_WORKERS = int(os.environ.get("OCR_MAX_WORKERS", "6"))
OCR_TIMEOUT_SEC = int(os.environ.get("OCR_TIMEOUT_SEC", "90"))
# 主路(Paddle)业务超时:超过即放弃,转兜底。是"业务阈值"而非"模型判死线"。
OCR_PRIMARY_TIMEOUT_SEC = int(os.environ.get("OCR_PRIMARY_TIMEOUT_SEC", "5"))
DEFAULT_MINIMAX_OCR_MODEL = "MiniMax-M2.7"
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
OCR_SF_RPM_LIMIT = int(os.environ.get("OCR_SF_RPM_LIMIT", "900"))
OCR_SF_TPM_LIMIT = int(os.environ.get("OCR_SF_TPM_LIMIT", "72000"))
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

# 预判跳过 Paddle 直接走 MiniMax 的阈值。
# 注意:worker 在下载阶段已把 >500KB 的图压到 ≤2048px,所以引擎拿到的图很少是绝对大图;
# "长图"按长宽比界定才有效(细长截图压缩后仍保留比例)。5s 超时是最终安全网。
OCR_PRIMARY_SKIP_BYTES = int(os.environ.get("OCR_PRIMARY_SKIP_BYTES", str(1024 * 1024)))   # 压缩后 >1MB = 极密集
OCR_PRIMARY_SKIP_DIM = int(os.environ.get("OCR_PRIMARY_SKIP_DIM", "2400"))                  # 长边 >2400px(抓未压缩大图)
OCR_PRIMARY_SKIP_ASPECT = float(os.environ.get("OCR_PRIMARY_SKIP_ASPECT", "3.5"))           # 长宽比 ≥3.5 = 长图
OCR_PRIMARY_SKIP_ASPECT_MIN_LONG = int(os.environ.get("OCR_PRIMARY_SKIP_ASPECT_MIN_LONG", "1800"))  # 且长边 ≥1800px
# 慢 channel 名单(channel_uuid 或 channel_name,逗号分隔):这些频道**只跳过长图**走 MiniMax,
# 小图仍走 Paddle(避免把整频道的小图也推给 MiniMax)。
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
# Paddle 返回空时是否再让 MiniMax 给二次意见(默认 是:防 Paddle 误判,且只调一次后即终态)
OCR_PRIMARY_EMPTY_FALLBACK = os.environ.get("OCR_PRIMARY_EMPTY_FALLBACK", "1") not in ("0", "false", "False", "")

_llm_count_lock = threading.Lock()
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
_OCR_CACHE_FILE = STATE_DIR / "ocr_cache.json"
_ocr_cache_lock = threading.Lock()
OCR_CACHE_MAX_ENTRIES = int(os.environ.get("OCR_CACHE_MAX_ENTRIES", "5000"))
OCR_CACHE_TTL_DAYS = int(os.environ.get("OCR_CACHE_TTL_DAYS", "14"))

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
    "OCR_PRIMARY_EMPTY_FALLBACK",
    "OCR_PRIMARY_SKIP_BYTES",
    "OCR_PRIMARY_SKIP_DIM",
    "OCR_PRIMARY_SKIP_ASPECT",
    "OCR_PRIMARY_SKIP_ASPECT_MIN_LONG",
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
}

# 这些路由调参在 import 时用默认值;真正生效前(首次 OCR)再用 .env.local 覆盖一次。
# 原因:build_env()/msgflowtrading.py 都不把 .env.local 注入进程环境,.env.local 只靠
# _load_env_files_once() 懒加载,晚于模块级常量求值。
_tunables_loaded = False


def _load_runtime_tunables():
    global _tunables_loaded
    global OCR_PRIMARY_TIMEOUT_SEC, OCR_PRIMARY_EMPTY_FALLBACK
    global OCR_PRIMARY_SKIP_BYTES, OCR_PRIMARY_SKIP_DIM
    global OCR_PRIMARY_SKIP_ASPECT, OCR_PRIMARY_SKIP_ASPECT_MIN_LONG
    global OCR_PADDLE_SKIP_CHANNELS, SILICONFLOW_OCR_PROMPT, OCR_SLOW_CHANNEL_MAX_LONG
    global OCR_MINIMAX_QUOTA_PROBE_SEC, OCR_MINIMAX_QUOTA_MAX_SEC
    global OCR_MINIMAX_NET_PAUSE_SEC, OCR_MINIMAX_CONNECT_TIMEOUT
    global OCR_SF_RPM_LIMIT, OCR_SF_TPM_LIMIT, OCR_SF_TOKEN_RESERVE, OCR_SF_RATE_MAX_WAIT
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
    OCR_MINIMAX_QUOTA_PROBE_SEC = _i("OCR_MINIMAX_QUOTA_PROBE_SEC", OCR_MINIMAX_QUOTA_PROBE_SEC)
    OCR_MINIMAX_QUOTA_MAX_SEC = _i("OCR_MINIMAX_QUOTA_MAX_SEC", OCR_MINIMAX_QUOTA_MAX_SEC)
    OCR_SLOW_CHANNEL_MAX_LONG = _i("OCR_SLOW_CHANNEL_MAX_LONG", OCR_SLOW_CHANNEL_MAX_LONG)
    OCR_MINIMAX_NET_PAUSE_SEC = _i("OCR_MINIMAX_NET_PAUSE_SEC", OCR_MINIMAX_NET_PAUSE_SEC)
    OCR_MINIMAX_CONNECT_TIMEOUT = _i("OCR_MINIMAX_CONNECT_TIMEOUT", OCR_MINIMAX_CONNECT_TIMEOUT)
    OCR_SF_RPM_LIMIT = _i("OCR_SF_RPM_LIMIT", OCR_SF_RPM_LIMIT)
    OCR_SF_TPM_LIMIT = _i("OCR_SF_TPM_LIMIT", OCR_SF_TPM_LIMIT)
    OCR_SF_TOKEN_RESERVE = _i("OCR_SF_TOKEN_RESERVE", OCR_SF_TOKEN_RESERVE)
    OCR_SF_RATE_MAX_WAIT = _i("OCR_SF_RATE_MAX_WAIT", OCR_SF_RATE_MAX_WAIT)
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


def _get_llm_count_file():
    today = datetime.date.today().isoformat()
    return LOG_DIR / f"llm_call_count_{today}.txt"


def _get_llm_count_today():
    fpath = _get_llm_count_file()
    try:
        with _llm_count_lock:
            return int(fpath.read_text().strip()) if fpath.exists() else 0
    except Exception:
        return 0


def _increment_llm_count():
    fpath = _get_llm_count_file()
    with _llm_count_lock:
        try:
            count = int(fpath.read_text().strip()) if fpath.exists() else 0
        except Exception:
            count = 0
        count += 1
        fpath.write_text(str(count), encoding="utf-8")
    return count


def _get_llm_log_file(task_tid=None):
    today = datetime.date.today().isoformat()
    if task_tid:
        return LOG_DIR / f"llm_task_{task_tid}_{today}.log"
    return LOG_DIR / f"llm_{today}.log"


def _llm_log(msg, level="INFO", task_tid=None):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = _get_llm_count_today()
    line = f"[{now}][{level}][TID={task_tid}] {msg} (today_llm_calls={total})"
    print(line, file=sys.stderr)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with _llm_count_lock:
        with open(_get_llm_log_file(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if task_tid:
            with open(_get_llm_log_file(task_tid), "a", encoding="utf-8") as f:
                f.write(line + "\n")


def _get_ocr_log_file(task_tid=None):
    today = datetime.date.today().isoformat()
    if task_tid:
        return LOG_DIR / f"ocr_task_{task_tid}_{today}.log"
    return LOG_DIR / f"ocr_{today}.log"


def _ocr_log(msg, level="INFO", task_tid=None):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{now}][{level}][TID={task_tid}] {msg}"
    print(line, file=sys.stderr)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(_get_ocr_log_file(task_tid), "a", encoding="utf-8") as f:
        f.write(line + "\n")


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
    return "\n".join(line for line in lines if line).strip()


def _parse_minimax_response(response_json):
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


# ============================================================
# 内容哈希缓存:同一张图(即使 image_key 变了)不重复 OCR
# ============================================================
def _image_sha256(b64_or_bytes):
    if isinstance(b64_or_bytes, str):
        try:
            raw = base64.b64decode(b64_or_bytes, validate=False)
        except Exception:
            raw = b64_or_bytes.encode("utf-8", "replace")
    else:
        raw = b64_or_bytes
    return hashlib.sha256(raw).hexdigest()


def _cache_load():
    try:
        return json.loads(_OCR_CACHE_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _cache_get(img_hash):
    with _ocr_cache_lock:
        entry = _cache_load().get(img_hash)
    if not entry:
        return None
    try:
        ts = float(entry.get("ts") or 0)
        if _time.time() - ts > OCR_CACHE_TTL_DAYS * 86400:
            return None
    except Exception:
        pass
    return entry.get("text") or None


def _cache_put(img_hash, text, provider, model):
    if not text:
        return
    with _ocr_cache_lock:
        cache = _cache_load()
        cache[img_hash] = {"text": text, "provider": provider, "model": model,
                           "ts": _time.time()}
        # 容量上限:超了按 ts 淘汰最旧的
        if len(cache) > OCR_CACHE_MAX_ENTRIES:
            for k in sorted(cache, key=lambda k: cache[k].get("ts", 0))[: len(cache) - OCR_CACHE_MAX_ENTRIES]:
                cache.pop(k, None)
        tmp = _OCR_CACHE_FILE.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_OCR_CACHE_FILE)
        except Exception as exc:
            print(f"[OCR] cache write failed: {exc}", file=sys.stderr)


# ============================================================
# 质量门控:空 / 重复循环幻觉(LOOP) / 截断
# ============================================================
def _max_consecutive_repeat(tokens):
    best = cur = 1 if tokens else 0
    for i in range(1, len(tokens)):
        cur = cur + 1 if tokens[i] == tokens[i - 1] else 1
        if cur > best:
            best = cur
    return best


def _classify_ocr_text(text):
    """返回 'empty' | 'loop' | 'good'。

    LOOP 判定(覆盖空格分隔的数字/价格阶梯 与 中文无空格片段两类幻觉):
      - 某 token 连续重复 >= 15;或
      - 文本较长(>200)且 唯一token占比 < 0.25;或
      - 文本较长(>300)且 前 6~12 字片段重复出现 > 12 次。
    """
    t = (text or "").strip()
    if not t:
        return "empty"
    toks = t.split()
    if _max_consecutive_repeat(toks) >= 15:
        return "loop"
    if len(toks) > 1 and len(t) > 200 and len(set(toks)) / len(toks) < 0.25:
        return "loop"
    if len(t) > 300:
        for L in (6, 8, 10, 12):
            if t.count(t[:L]) > 12:
                return "loop"
    return "good"


# ============================================================
# 结构化事件日志:每次 OCR 尝试一行 JSONL,便于排查/回放
# ============================================================
def _ocr_events_file():
    today = datetime.date.today().isoformat()
    return LOG_DIR / f"ocr_events_{today}.jsonl"


def _ocr_event(ev: dict):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ev = {"ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **ev}
    try:
        with _llm_count_lock:
            with open(_ocr_events_file(), "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[OCR] event log failed: {exc}", file=sys.stderr)


def _image_dims_from_bytes(raw):
    """无依赖地从图片字节头解析 (width, height)。支持 PNG/JPEG/GIF/BMP。
    解析不出返回 (0, 0)。不依赖 PIL —— worker 的 python 不一定装了 PIL。"""
    n = len(raw)
    if n < 26:
        return 0, 0
    try:
        # PNG: 8字节签名 + IHDR(width@16, height@20,大端)
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
        # GIF: width@6, height@8(小端)
        if raw[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(raw[6:8], "little"), int.from_bytes(raw[8:10], "little")
        # BMP: width@18, height@22(小端,有符号)
        if raw[:2] == b"BM":
            w = int.from_bytes(raw[18:22], "little", signed=True)
            h = int.from_bytes(raw[22:26], "little", signed=True)
            return abs(w), abs(h)
        # JPEG: 扫描 SOF 段
        if raw[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < n:
                if raw[i] != 0xFF:
                    i += 1
                    continue
                marker = raw[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h = int.from_bytes(raw[i + 5:i + 7], "big")
                    w = int.from_bytes(raw[i + 7:i + 9], "big")
                    return w, h
                if marker == 0x01 or 0xD0 <= marker <= 0xD9:
                    i += 2  # 无长度的独立标记
                else:
                    i += 2 + int.from_bytes(raw[i + 2:i + 4], "big")  # 带长度的段
    except Exception:
        return 0, 0
    return 0, 0


def _image_meta(b64_data):
    """返回 (size_bytes, width, height) — 解析失败 dims 给 0。"""
    try:
        raw = base64.b64decode(b64_data, validate=False)
    except Exception:
        return (len(b64_data), 0, 0)
    w, h = _image_dims_from_bytes(raw)
    if not w or not h:
        # 头部解析不出时,若 PIL 可用再兜底一次(支持 WEBP 等)
        try:
            from PIL import Image
            import io as _io
            with Image.open(_io.BytesIO(raw)) as im:
                w, h = im.size
        except Exception:
            pass
    return (len(raw), w, h)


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


def _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid):
    url = "https://api.minimaxi.com/v1/coding_plan/vlm"
    model = _get_minimax_ocr_model()
    headers = {
        "Authorization": f"Bearer {_get_minimax_api_key()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "prompt": OCR_PROMPT,
        "image_url": f"data:image/jpeg;base64,{b64_data}",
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


def _call_siliconflow_ocr(b64_data, model, timeout_sec):
    """调用 SiliconFlow OpenAI 兼容接口。返回 (text, finish_reason)。"""
    headers = {
        "Authorization": f"Bearer {_get_siliconflow_api_key()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": _SF_MAX_TOKENS.get(model, 4096),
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
    """预判:超大图/长图(高长宽比)/慢 channel → 跳过 Paddle 直接走 MiniMax。返回 reason 或 None。"""
    if size_bytes > OCR_PRIMARY_SKIP_BYTES:
        return f"big_bytes:{size_bytes}>{OCR_PRIMARY_SKIP_BYTES}"
    long_side, short_side = max(w, h), min(w, h)
    if long_side > OCR_PRIMARY_SKIP_DIM:
        return f"big_dim:{w}x{h}>{OCR_PRIMARY_SKIP_DIM}"
    if short_side > 0:
        aspect = long_side / short_side
        if aspect >= OCR_PRIMARY_SKIP_ASPECT and long_side >= OCR_PRIMARY_SKIP_ASPECT_MIN_LONG:
            return f"long_image:aspect={aspect:.1f},{w}x{h}"
    if OCR_PADDLE_SKIP_CHANNELS:
        if (ctx.get("channel_uuid") in OCR_PADDLE_SKIP_CHANNELS
                or ctx.get("channel_name") in OCR_PADDLE_SKIP_CHANNELS):
            # 慢 channel:只跳过长图(长边 > 阈值),小图仍走 Paddle
            if long_side > OCR_SLOW_CHANNEL_MAX_LONG:
                return f"slow_channel_long:{w}x{h}>{OCR_SLOW_CHANNEL_MAX_LONG}"
    return None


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

    def base_event(**extra):
        ev = {"channel_name": channel_name, "channel_uuid": ctx.get("channel_uuid"),
              "chat_id": chat_id, "message_id": message_id, "image_key": image_key,
              "image_size": size_bytes, "dimensions": f"{w}x{h}", "attempts": attempts,
              "image_hash": img_hash[:16], "task_tid": task_tid}
        ev.update(extra)
        return ev

    # 0) 缓存命中
    cached = _cache_get(img_hash)
    if cached:
        _ocr_event(base_event(stage="cache", provider="cache", status="hit",
                              output_len=len(cached)))
        _ocr_log(f"{msg_tag} cache hit hash={img_hash[:12]} len={len(cached)}", task_tid=task_tid)
        return (message_id, cached)

    sf_available = _has_siliconflow_key_source()
    fallback_reason = None

    # 1) 主路 Paddle(SiliconFlow):仅 attempts==0、有 key、未被预判跳过、未熔断
    if sf_available and attempts == 0:
        skip_reason = _should_skip_primary(size_bytes, w, h, ctx)
        sf_pause, sf_pr = _siliconflow_pause_remaining()
        if skip_reason:
            fallback_reason = f"skip_primary:{skip_reason}"
        elif sf_pause > 0:
            fallback_reason = f"siliconflow_paused:{sf_pause}s"
        else:
            model = _get_siliconflow_ocr_model()
            # 去红水印:仅"小聊天图"(红=水印盖文字);大图/无红/缺 cv2 自动跳过,返回原图。
            b64_for_paddle = b64_data
            wm = {}
            if _wm is not None:
                try:
                    _cleaned_img, wm = _wm.remove_red_watermark(
                        base64.b64decode(b64_data, validate=False), image_key=image_key)
                    if wm.get("applied"):
                        b64_for_paddle = base64.b64encode(_cleaned_img).decode("ascii")
                except Exception as _wexc:
                    wm = {"applied": False, "reason": f"wm_error:{type(_wexc).__name__}"}
            wm_fields = {"wm_applied": wm.get("applied"), "wm_red_ratio": wm.get("red_ratio"),
                         "wm_ms": wm.get("elapsed_ms"), "wm_reason": wm.get("reason")} if wm else {}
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
                        text, finish_reason, sf_tokens = _call_siliconflow_ocr(b64_for_paddle, model, OCR_PRIMARY_TIMEOUT_SEC)
                finally:
                    try:
                        _sf_rate_limiter.reconcile(rl_handle, sf_tokens)
                    except Exception:
                        pass
                latency_ms = int((_time.perf_counter() - t0) * 1000)
                cleaned = _clean_ocr_text(text)
                verdict = _classify_ocr_text(cleaned)
                truncated = finish_reason == "length"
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
                # 主路结果不可用
                fallback_reason = "truncated" if truncated else verdict  # empty|loop|truncated
                # Paddle 判空:若不做二次确认,直接终态"无文字",省 MiniMax 额度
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
                _ocr_log(f"{msg_tag} primary reject ({fallback_reason}) provider=siliconflow "
                         f"time={latency_ms}ms -> fallback", "WARN", task_tid)
            except requests.exceptions.Timeout:
                latency_ms = int((_time.perf_counter() - t0) * 1000)
                fallback_reason = f"timeout>{OCR_PRIMARY_TIMEOUT_SEC}s"
                _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                      prompt_version=PROMPT_VERSION_SILICONFLOW, latency_ms=latency_ms,
                                      status="timeout", fallback_reason=fallback_reason, **wm_fields))
                _ocr_log(f"{msg_tag} primary TIMEOUT>{OCR_PRIMARY_TIMEOUT_SEC}s -> fallback",
                         "WARN", task_tid)
            except Exception as exc:
                latency_ms = int((_time.perf_counter() - t0) * 1000)
                fallback_reason = f"error:{type(exc).__name__}"
                if _is_siliconflow_breaker_error(exc):
                    _pause_siliconflow(str(exc))
                _ocr_event(base_event(stage="primary", provider="siliconflow", model=model,
                                      prompt_version=PROMPT_VERSION_SILICONFLOW, latency_ms=latency_ms,
                                      status="error", error_code=str(exc)[:200],
                                      fallback_reason=fallback_reason, **wm_fields))
                _ocr_log(f"{msg_tag} primary error {type(exc).__name__}: {exc} -> fallback",
                         "ERROR", task_tid)
    elif not sf_available and attempts == 0:
        fallback_reason = "no_siliconflow_key"
    else:
        fallback_reason = f"backfill_attempts={attempts}"

    # 2) 兜底 MiniMax(只兜底,不重试 Paddle)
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
        return (message_id, None)

    latency_ms = int((_time.perf_counter() - t0) * 1000)
    if text:
        cleaned = _clean_ocr_text(text)
        verdict = _classify_ocr_text(cleaned)
        _cache_put(img_hash, cleaned, "minimax", model)
        _ocr_event(base_event(stage="fallback", provider="minimax", model=model,
                              prompt_version=PROMPT_VERSION_MINIMAX, latency_ms=latency_ms,
                              status="success", verdict=verdict, output_len=len(cleaned),
                              fallback_reason=fallback_reason, text_preview=cleaned[:200]))
        _ocr_log(f"{msg_tag} success provider=minimax len={len(cleaned)} time={latency_ms}ms",
                 task_tid=task_tid)
        return (message_id, cleaned)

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

    workers = max_workers or OCR_MAX_WORKERS
    results = [None] * len(items)
    successes = 0
    errors = 0
    if contexts is None:
        contexts = [None] * len(items)

    _llm_log(f"[BATCH] start total={len(items)} workers={workers}", "BATCH", task_tid)
    batch_start = _time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_ocr_one, (img_b64, msg_id), task_tid, contexts[idx]): idx
            for idx, (img_b64, msg_id) in enumerate(items)
        }

        for future in concurrent.futures.as_completed(futures):
            idx = futures[future]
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
