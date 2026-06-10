"""
ocr_engine.py - 图片 OCR 引擎

Provider:
- MiniMax VLM only
"""

import base64
import concurrent.futures
import datetime
import json
import os
import re
import sys
import threading
import time as _time
import traceback
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
LOG_DIR = BASE_DIR / "logs"
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
OCR_MAX_WORKERS = int(os.environ.get("OCR_MAX_WORKERS", "2"))
OCR_TIMEOUT_SEC = int(os.environ.get("OCR_TIMEOUT_SEC", "90"))

_llm_count_lock = threading.Lock()
_minimax_api_key = None
_env_files_loaded = False
_provider_state_lock = threading.Lock()
_minimax_disabled_reason = None
_minimax_pause_until_ts = 0.0
_minimax_pause_reason = None
_MINIMAX_QUOTA_STATE_FILE = STATE_DIR / "minimax_ocr_quota_state.json"

_MINIMAX_KEY_ENV_NAMES = (
    "MINIMAX_API_KEY",
    "MiniMax_API_KEY",
)

_ENV_FILE_NAMES = (
    ".env.local",
    ".env.production",
    ".env.vercel.runtime",
    ".env.vercel.runtime2",
    ".env",
)

_ENV_KEYS_TO_IMPORT = {
    "MiniMax_API_KEY",
    "MINIMAX_API_KEY",
}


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
    msg = str(exc).lower()
    return "usage limit exceeded" in msg or "business status 2056" in msg


def _quota_pause_seconds(reason):
    msg = str(reason)
    iso_match = re.search(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)?)", msg)
    if iso_match:
        try:
            iso_text = iso_match.group(1).replace("Z", "+00:00")
            target = datetime.datetime.fromisoformat(iso_text)
            now = datetime.datetime.now(target.tzinfo) if target.tzinfo else datetime.datetime.now()
            if target > now:
                return max(60, min(6 * 3600, int((target - now).total_seconds()) + 30))
        except Exception:
            pass
    minute_match = re.search(r"reset[^0-9]*(\d{1,2}):(\d{2})", msg, re.IGNORECASE)
    if minute_match:
        now = datetime.datetime.now()
        target = now.replace(
            hour=int(minute_match.group(1)),
            minute=int(minute_match.group(2)),
            second=0,
            microsecond=0,
        )
        if target <= now:
            target += datetime.timedelta(days=1)
        return max(60, min(3600, int((target - now).total_seconds()) + 30))
    return 600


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


def _pause_minimax_for_quota(reason):
    global _minimax_pause_until_ts, _minimax_pause_reason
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


def _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid):
    url = "https://api.minimaxi.com/v1/coding_plan/vlm"
    headers = {
        "Authorization": f"Bearer {_get_minimax_api_key()}",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": OCR_PROMPT,
        "image_url": f"data:image/jpeg;base64,{b64_data}",
    }
    _llm_log(f"{msg_tag} [CALL #{call_num}] POST {url}", "LLM_CALL", task_tid)
    req_start = _time.perf_counter()
    response = requests.post(url, headers=headers, json=payload, timeout=OCR_TIMEOUT_SEC)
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


def _ocr_one(args, task_tid=None):
    image_path_or_base64, message_id = args
    msg_tag = f"[msg_id={message_id}]" if message_id else "[msg_id=unknown]"
    is_path = os.path.exists(image_path_or_base64)
    start_ms = _time.perf_counter()

    try:
        if is_path:
            file_size = os.path.getsize(image_path_or_base64)
            with open(image_path_or_base64, "rb") as f:
                b64_data = base64.b64encode(f.read()).decode("ascii")
            _llm_log(
                f"{msg_tag} image loaded from path={image_path_or_base64} size={file_size} bytes",
                task_tid=task_tid,
            )
        else:
            b64_data = image_path_or_base64
            _llm_log(f"{msg_tag} image provided as base64 len={len(b64_data)}", task_tid=task_tid)

        if not _has_minimax_key_source():
            raise RuntimeError("MiniMax API key not configured")
        if _is_minimax_disabled():
            _llm_log(f"{msg_tag} MiniMax disabled for this worker", "WARN", task_tid)
            return (message_id, None)
        pause_remaining, pause_reason = _minimax_quota_pause_remaining()
        if pause_remaining > 0:
            _llm_log(
                f"{msg_tag} MiniMax quota pause active {pause_remaining}s: {pause_reason}",
                "WARN",
                task_tid,
            )
            return (message_id, None)

        call_num = _increment_llm_count()
        try:
            text = _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid)
        except Exception as exc:
            _llm_log(f"{msg_tag} MiniMax failed: {type(exc).__name__}: {exc}", "ERROR", task_tid)
            if _is_invalid_minimax_key_error(exc):
                _disable_minimax(str(exc))
                _llm_log(f"{msg_tag} MiniMax disabled for this worker: {exc}", "WARN", task_tid)
            elif _is_minimax_quota_error(exc):
                pause_sec = _pause_minimax_for_quota(str(exc))
                _llm_log(f"{msg_tag} MiniMax quota pause for {pause_sec}s: {exc}", "WARN", task_tid)
            return (message_id, None)

        if text:
            text = _clean_ocr_text(text)
            total_ms = int((_time.perf_counter() - start_ms) * 1000)
            _ocr_log(
                f"{msg_tag} success provider=minimax text_len={len(text)} total_time={total_ms}ms",
                task_tid=task_tid,
            )
            return (message_id, text)

        _ocr_log(f"{msg_tag} success but empty content", task_tid=task_tid)
        return (message_id, None)

    except requests.exceptions.Timeout:
        _llm_log(f"{msg_tag} TIMEOUT > {OCR_TIMEOUT_SEC}s", "ERROR", task_tid)
        _ocr_log(f"{msg_tag} TIMEOUT > {OCR_TIMEOUT_SEC}s", "ERROR", task_tid)
        return (message_id, None)
    except requests.exceptions.ConnectionError as exc:
        _llm_log(f"{msg_tag} connection error {type(exc).__name__}: {exc}", "ERROR", task_tid)
        _ocr_log(f"{msg_tag} connection error {exc}", "ERROR", task_tid)
        return (message_id, None)
    except Exception as exc:
        _llm_log(f"{msg_tag} exception {type(exc).__name__}: {exc}", "ERROR", task_tid)
        _ocr_log(f"{msg_tag} exception {type(exc).__name__}: {exc}", "ERROR", task_tid)
        return (message_id, None)


def ocr(image_path_or_base64, message_id=None, task_tid=None):
    _, text = _ocr_one((image_path_or_base64, message_id), task_tid=task_tid)
    return text


def ocr_batch(items, max_workers=None, task_tid=None):
    if not items:
        return []

    workers = max_workers or OCR_MAX_WORKERS
    results = [None] * len(items)
    successes = 0
    errors = 0

    _llm_log(f"[BATCH] start total={len(items)} workers={workers}", "BATCH", task_tid)
    batch_start = _time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_ocr_one, (img_b64, msg_id), task_tid): idx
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
