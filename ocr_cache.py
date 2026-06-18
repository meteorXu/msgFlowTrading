import base64
import hashlib
import json
import os
import sys
import threading
import time as _time
from pathlib import Path


BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
_OCR_CACHE_FILE = STATE_DIR / "ocr_cache.json"
_ocr_cache_lock = threading.Lock()
OCR_CACHE_MAX_ENTRIES = int(os.environ.get("OCR_CACHE_MAX_ENTRIES", "5000"))
OCR_CACHE_TTL_DAYS = int(os.environ.get("OCR_CACHE_TTL_DAYS", "14"))


def image_sha256(b64_or_bytes):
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


def cache_get(img_hash):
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


def cache_put(img_hash, text, provider, model):
    if not text:
        return
    with _ocr_cache_lock:
        cache = _cache_load()
        cache[img_hash] = {
            "text": text,
            "provider": provider,
            "model": model,
            "ts": _time.time(),
        }
        if len(cache) > OCR_CACHE_MAX_ENTRIES:
            for key in sorted(cache, key=lambda k: cache[k].get("ts", 0))[: len(cache) - OCR_CACHE_MAX_ENTRIES]:
                cache.pop(key, None)
        tmp = _OCR_CACHE_FILE.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_OCR_CACHE_FILE)
        except Exception as exc:
            print(f"[OCR] cache write failed: {exc}", file=sys.stderr)
