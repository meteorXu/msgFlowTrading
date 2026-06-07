"""
ocr_engine.py - 图片 OCR 引擎

Primary:
- MiniMax VLM

Fallback:
- Current Codex LLM Responses-compatible endpoint, default https://new.sharedchat.cc/codex

GLM Fallback:
- 智谱 GLM Chat Completions API, default glm-5.1
"""

import base64
import concurrent.futures
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time as _time
import tempfile
import traceback
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
LOG_DIR = BASE_DIR / "logs"
OCR_MAX_WORKERS = 6
OCR_TIMEOUT_SEC = 40
DEFAULT_FALLBACK_TIMEOUT_SEC = 90
DEFAULT_OPENAI_ENDPOINT = os.environ.get("OPENAI_BASE_URL", "https://new.sharedchat.cc/codex")
DEFAULT_OPENAI_MODEL = "gpt-5.5"
DEFAULT_GLM_ENDPOINT = "https://open.bigmodel.cn/api/paas/v4"
DEFAULT_GLM_MODEL = "glm-5.1"

_llm_count_lock = threading.Lock()
_minimax_api_key = None
_openai_api_key = None
_glm_api_key = None
_env_files_loaded = False
_initial_env_keys = set(os.environ.keys())
_initial_env_values = dict(os.environ)

_MINIMAX_KEY_ENV_NAMES = (
    "MINIMAX_API_KEY",
    "MiniMax_API_KEY",
)

_OPENAI_KEY_ENV_NAMES = (
    "OCR_FALLBACK_API_KEY",
    "LLM_FALLBACK_API_KEY",
    "OPENAI_API_KEY",
)

_GLM_KEY_ENV_NAMES = (
    "OCR_GLM_API_KEY",
    "GLM_API_KEY",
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
    "OPENAI_API_KEY",
    "OCR_FALLBACK_API_KEY",
    "LLM_FALLBACK_API_KEY",
    "OCR_FALLBACK_PROVIDER",
    "OCR_FALLBACK_ENDPOINT",
    "OCR_FALLBACK_MODEL",
    "LLM_FALLBACK_PROVIDER",
    "LLM_FALLBACK_ENDPOINT",
    "LLM_FALLBACK_MODEL",
    "OCR_GLM_API_KEY",
    "GLM_API_KEY",
    "OCR_GLM_ENDPOINT",
    "OCR_GLM_MODEL",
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


def _read_env_file_values(path: Path):
    values = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            parsed = _parse_env_line(line)
            if not parsed:
                continue
            key, value = parsed
            if value:
                values[key] = value
    return values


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


def _read_openai_key_from_config(path: Path) -> str:
    cfg = _read_json(path)
    return (
        cfg.get("model_providers", {}).get("OpenAI", {}).get("api_key", "")
        or cfg.get("model_providers", {}).get("OpenAI", {}).get("apiKey", "")
        or cfg.get("OPENAI_API_KEY", "")
        or cfg.get("openai_api_key", "")
    )


def _read_key_from_env(names):
    _load_env_files_once()
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return name, value
    return None, ""


def _read_fallback_key_from_matching_env_file():
    active_endpoint = _responses_endpoint()
    active_model = _fallback_model()
    fallback_keys = {
        "OCR_FALLBACK_PROVIDER",
        "OCR_FALLBACK_ENDPOINT",
        "OCR_FALLBACK_MODEL",
        "LLM_FALLBACK_PROVIDER",
        "LLM_FALLBACK_ENDPOINT",
        "LLM_FALLBACK_MODEL",
    }
    for path in _candidate_env_paths():
        if not path.exists():
            continue
        try:
            values = _read_env_file_values(path)
        except Exception:
            continue
        if not any(values.get(key) for key in fallback_keys):
            continue
        file_endpoint = values.get("OCR_FALLBACK_ENDPOINT") or values.get("LLM_FALLBACK_ENDPOINT") or ""
        if file_endpoint:
            candidate_endpoint = _normalize_endpoint(file_endpoint)
            if candidate_endpoint.endswith("/responses"):
                normalized_candidate = candidate_endpoint
            elif candidate_endpoint.endswith("/v1"):
                normalized_candidate = f"{candidate_endpoint}/responses"
            else:
                normalized_candidate = f"{candidate_endpoint}/v1/responses"
            if normalized_candidate != active_endpoint:
                continue
        file_model = values.get("OCR_FALLBACK_MODEL") or values.get("LLM_FALLBACK_MODEL") or ""
        if file_model and file_model.strip() != active_model:
            continue
        for key_name in _OPENAI_KEY_ENV_NAMES:
            key = values.get(key_name, "").strip()
            if key:
                return path, key_name, key
    return None, "", ""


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


def _get_openai_api_key():
    global _openai_api_key
    if _openai_api_key is not None:
        return _openai_api_key

    active_endpoint = _responses_endpoint()
    if "new.sharedchat.cc/codex" in active_endpoint:
        for env_name in ("CODEX_API_KEY", "OPENAI_API_KEY"):
            value = _initial_env_values.get(env_name, "").strip()
            if value:
                _openai_api_key = value
                print(f"[OCR] Fallback key loaded from process env {env_name} (len={len(value)})", file=sys.stderr)
                return _openai_api_key

    env_name, value = _read_key_from_env(("OCR_FALLBACK_API_KEY", "LLM_FALLBACK_API_KEY"))
    if value:
        _openai_api_key = value
        print(f"[OCR] Fallback key loaded from env {env_name} (len={len(value)})", file=sys.stderr)
        return _openai_api_key

    path, env_name, value = _read_fallback_key_from_matching_env_file()
    if value:
        _openai_api_key = value
        print(f"[OCR] Fallback key loaded from {path} {env_name} (len={len(value)})", file=sys.stderr)
        return _openai_api_key

    if "OPENAI_API_KEY" in _initial_env_keys:
        value = _initial_env_values.get("OPENAI_API_KEY", "").strip()
        if value:
            _openai_api_key = value
            print(f"[OCR] Fallback key loaded from process env OPENAI_API_KEY (len={len(value)})", file=sys.stderr)
            return _openai_api_key

    env_name, value = _read_key_from_env(("OPENAI_API_KEY",))
    if value:
        _openai_api_key = value
        print(f"[OCR] Fallback key loaded from env {env_name} (len={len(value)})", file=sys.stderr)
        return _openai_api_key

    errors = []
    for path in _candidate_config_paths():
        if not path.exists():
            continue
        try:
            key = _read_openai_key_from_config(path).strip()
            if key:
                _openai_api_key = key
                print(f"[OCR] Fallback key loaded from {path} (len={len(key)})", file=sys.stderr)
                return _openai_api_key
        except Exception as exc:
            errors.append(f"{path}: {exc}")

    raise RuntimeError(
        "Unable to load OpenAI fallback API key. Set OPENAI_API_KEY or configure it in openclaw config. "
        f"Tried: {errors}"
    )


def _fallback_enabled() -> bool:
    _load_env_files_once()
    provider = (
        os.environ.get("OCR_FALLBACK_PROVIDER")
        or os.environ.get("LLM_FALLBACK_PROVIDER")
        or ""
    ).strip().lower()
    return provider == "openai"


def _normalize_endpoint(endpoint: str) -> str:
    return endpoint.strip().rstrip("/")


def _responses_endpoint() -> str:
    _load_env_files_once()
    base = _normalize_endpoint(
        os.environ.get("OCR_FALLBACK_ENDPOINT")
        or os.environ.get("LLM_FALLBACK_ENDPOINT")
        or DEFAULT_OPENAI_ENDPOINT
    )
    if base.endswith("/responses"):
        return base
    if base.endswith("/v1"):
        return f"{base}/responses"
    return f"{base}/v1/responses"


def _fallback_model() -> str:
    _load_env_files_once()
    return (
        os.environ.get("OCR_FALLBACK_MODEL")
        or os.environ.get("LLM_FALLBACK_MODEL")
        or DEFAULT_OPENAI_MODEL
    ).strip()


def _glm_fallback_enabled() -> bool:
    _load_env_files_once()
    return bool(os.environ.get("OCR_GLM_API_KEY", "").strip()
                or os.environ.get("GLM_API_KEY", "").strip())


def _glm_endpoint() -> str:
    _load_env_files_once()
    base = _normalize_endpoint(
        os.environ.get("OCR_GLM_ENDPOINT")
        or DEFAULT_GLM_ENDPOINT
    )
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _glm_model() -> str:
    _load_env_files_once()
    return (
        os.environ.get("OCR_GLM_MODEL")
        or DEFAULT_GLM_MODEL
    ).strip()


def _get_glm_api_key():
    global _glm_api_key
    if _glm_api_key is not None:
        return _glm_api_key

    env_name, value = _read_key_from_env(_GLM_KEY_ENV_NAMES)
    if value:
        _glm_api_key = value
        print(f"[OCR] GLM key loaded from env {env_name} (len={len(value)})", file=sys.stderr)
        return _glm_api_key

    raise RuntimeError(
        "Unable to load GLM API key. Set OCR_GLM_API_KEY or GLM_API_KEY."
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


def _parse_openai_response(response_json):
    if isinstance(response_json.get("output_text"), str) and response_json["output_text"].strip():
        return response_json["output_text"].strip()

    texts = []
    for item in response_json.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            text = part.get("text") or part.get("content") or ""
            if text:
                texts.append(text)
    return "\n".join(texts).strip()


OCR_PROMPT = (
    "Read the attached image as OCR. Return only the original visible text in the image. "
    "Do not summarize, translate, explain, add labels, or add markdown. "
    "Strictly exclude watermark text, promotional overlay text, QR-code prompts, account "
    "handles, and other non-content noise. "
    "If there is no readable text, return an empty string."
)


def _build_fallback_payload(b64_data):
    return {
        "model": _fallback_model(),
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": OCR_PROMPT},
                    {
                        "type": "input_image",
                        "image_url": f"data:image/jpeg;base64,{b64_data}",
                    },
                ],
            }
        ],
        "max_output_tokens": 2048,
    }



def _build_glm_payload(b64_data):
    return {
        "model": _glm_model(),
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": OCR_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_data}"},
                    },
                ],
            }
        ],
        "max_tokens": 2048,
    }


def _parse_glm_response(response_json):
    for choice in response_json.get("choices") or []:
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if content.strip():
            return content.strip()
    return ""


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


def _codex_cli_enabled() -> bool:
    return "new.sharedchat.cc/codex" in _responses_endpoint()


def _call_codex_cli_fallback(b64_data, msg_tag, call_num, task_tid):
    codex_bin = shutil.which("codex") or shutil.which("codex.cmd")
    if not codex_bin:
        raise RuntimeError("codex CLI not found in PATH")

    with tempfile.TemporaryDirectory(prefix="msgflow_ocr_") as tmp_dir:
        image_path = Path(tmp_dir) / "ocr_image.jpg"
        output_path = Path(tmp_dir) / "codex_ocr.txt"
        image_path.write_bytes(base64.b64decode(b64_data))
        cmd = [
            codex_bin,
            "-a",
            "never",
            "-c",
            'model_reasoning_effort="low"',
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-C",
            str(BASE_DIR),
            "-m",
            _fallback_model(),
            "-i",
            str(image_path),
            "-o",
            str(output_path),
            OCR_PROMPT,
        ]
        _llm_log(f"{msg_tag} [CALL #{call_num}] CODEX_CLI FALLBACK model={_fallback_model()}", "LLM_CALL", task_tid)
        req_start = _time.perf_counter()
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(OCR_TIMEOUT_SEC, DEFAULT_FALLBACK_TIMEOUT_SEC),
        )
        elapsed_ms = int((_time.perf_counter() - req_start) * 1000)
        stdout_tail = (proc.stdout or "")[-500:].replace("\n", "\\n")
        stderr_tail = (proc.stderr or "")[-500:].replace("\n", "\\n")
        _llm_log(
            f"{msg_tag} [CALL #{call_num}] CODEX_CLI RESP exit={proc.returncode} "
            f"elapsed={elapsed_ms}ms stdout_tail={stdout_tail} stderr_tail={stderr_tail}",
            "LLM_RESP",
            task_tid,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"codex CLI fallback exit {proc.returncode}: {stderr_tail or stdout_tail}")
        if not output_path.exists():
            raise RuntimeError("codex CLI fallback did not create output file")
        return output_path.read_text(encoding="utf-8", errors="replace").strip()


def _call_openai_fallback(b64_data, msg_tag, call_num, task_tid):
    url = _responses_endpoint()
    if _codex_cli_enabled():
        return _call_codex_cli_fallback(b64_data, msg_tag, call_num, task_tid)

    headers = {
        "Authorization": f"Bearer {_get_openai_api_key()}",
        "Content-Type": "application/json",
    }
    payload = _build_fallback_payload(b64_data)
    _llm_log(f"{msg_tag} [CALL #{call_num}] FALLBACK POST {url}", "LLM_CALL", task_tid)
    req_start = _time.perf_counter()
    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=max(OCR_TIMEOUT_SEC, DEFAULT_FALLBACK_TIMEOUT_SEC),
    )
    elapsed_ms = int((_time.perf_counter() - req_start) * 1000)
    _llm_log(
        f"{msg_tag} [CALL #{call_num}] FALLBACK RESP status={response.status_code} "
        f"elapsed={elapsed_ms}ms response_body={response.text[:800]}",
        "LLM_RESP",
        task_tid,
    )
    if response.status_code != 200:
        raise RuntimeError(f"fallback HTTP {response.status_code}: {response.text[:300]}")
    return _parse_openai_response(response.json())


def _call_glm_fallback(b64_data, msg_tag, call_num, task_tid):
    url = _glm_endpoint()
    headers = {
        "Authorization": f"Bearer {_get_glm_api_key()}",
        "Content-Type": "application/json",
    }
    payload = _build_glm_payload(b64_data)
    _llm_log(f"{msg_tag} [CALL #{call_num}] GLM FALLBACK POST {url}", "LLM_CALL", task_tid)
    req_start = _time.perf_counter()
    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=max(OCR_TIMEOUT_SEC, DEFAULT_FALLBACK_TIMEOUT_SEC),
    )
    elapsed_ms = int((_time.perf_counter() - req_start) * 1000)
    _llm_log(
        f"{msg_tag} [CALL #{call_num}] GLM FALLBACK RESP status={response.status_code} "
        f"elapsed={elapsed_ms}ms response_body={response.text[:800]}",
        "LLM_RESP",
        task_tid,
    )
    if response.status_code != 200:
        raise RuntimeError(f"glm fallback HTTP {response.status_code}: {response.text[:300]}")
    return _parse_glm_response(response.json())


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

        call_num = _increment_llm_count()
        text = None
        primary_err = None
        fallback_err = None

        if _has_minimax_key_source():
            try:
                text = _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid)
            except Exception as exc:
                primary_err = exc
                _llm_log(f"{msg_tag} primary MiniMax failed: {type(exc).__name__}: {exc}", "WARN", task_tid)
                if _fallback_enabled():
                    try:
                        text = _call_openai_fallback(b64_data, msg_tag, call_num, task_tid)
                    except Exception as exc2:
                        fallback_err = exc2
                        _llm_log(f"{msg_tag} OpenAI fallback failed: {type(exc2).__name__}: {exc2}", "WARN", task_tid)
                        if _glm_fallback_enabled():
                            text = _call_glm_fallback(b64_data, msg_tag, call_num, task_tid)
                        else:
                            raise
                else:
                    raise
        elif _fallback_enabled():
            primary_err = RuntimeError("MiniMax API key not configured")
            _llm_log(f"{msg_tag} MiniMax key missing, using fallback OCR", "WARN", task_tid)
            try:
                text = _call_openai_fallback(b64_data, msg_tag, call_num, task_tid)
            except Exception as exc2:
                fallback_err = exc2
                _llm_log(f"{msg_tag} OpenAI fallback failed: {type(exc2).__name__}: {exc2}", "WARN", task_tid)
                if _glm_fallback_enabled():
                    text = _call_glm_fallback(b64_data, msg_tag, call_num, task_tid)
                else:
                    raise
        elif _glm_fallback_enabled():
            primary_err = RuntimeError("MiniMax API key not configured")
            _llm_log(f"{msg_tag} MiniMax key missing, using GLM fallback OCR", "WARN", task_tid)
            text = _call_glm_fallback(b64_data, msg_tag, call_num, task_tid)
        else:
            text = _call_minimax_ocr(b64_data, msg_tag, call_num, task_tid)

        if text:
            text = _clean_ocr_text(text)
            total_ms = int((_time.perf_counter() - start_ms) * 1000)
            if fallback_err:
                provider = "glm_fallback"
            elif primary_err:
                provider = "fallback"
            else:
                provider = "primary"
            _ocr_log(
                f"{msg_tag} success provider={provider} text_len={len(text)} total_time={total_ms}ms",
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
