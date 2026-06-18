import datetime
import json
import os
import re
import threading
from pathlib import Path


BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)


def safe_state_key(value):
    return re.sub(r"[^a-zA-Z0-9_-]", "_", str(value or "unknown"))


def read_json(path, fallback):
    try:
        if not path.exists():
            return fallback
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data
    except Exception:
        return fallback


def atomic_write_json(path, value):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def remove_if_exists(path):
    try:
        if path.exists():
            path.unlink()
    except Exception as exc:
        print(f"[STATE] cleanup failed path={path.name}: {exc}")


def ingest_outbox_path(channel_uuid):
    return STATE_DIR / f"ingest_outbox_{safe_state_key(channel_uuid)}.json"


def load_ingest_outbox(channel_uuid):
    if not channel_uuid:
        return []
    path = ingest_outbox_path(channel_uuid)
    data = read_json(path, [])
    if isinstance(data, list):
        if data:
            print(f"[INGEST] loaded {len(data)} pending message(s) from outbox")
        return data
    return []


def save_ingest_outbox(channel_uuid, ingest_queue):
    if not channel_uuid:
        return
    path = ingest_outbox_path(channel_uuid)
    if not ingest_queue:
        remove_if_exists(path)
        return
    try:
        atomic_write_json(path, ingest_queue)
    except Exception as exc:
        print(f"[INGEST] outbox save failed: {exc}")


def message_state_path(channel_uuid):
    return STATE_DIR / f"message_state_{safe_state_key(channel_uuid)}.json"


def update_message_state(channel_uuid, feishu_msg_id, **fields):
    if not channel_uuid or not feishu_msg_id:
        return
    path = message_state_path(channel_uuid)
    try:
        data = read_json(path, {})
        if not isinstance(data, dict):
            data = {}
        current = data.get(feishu_msg_id) if isinstance(data.get(feishu_msg_id), dict) else {}
        now = datetime.datetime.now().isoformat()
        current.update(fields)
        current["updatedAt"] = now
        current.setdefault("createdAt", now)
        data[feishu_msg_id] = current
        if len(data) > 5000:
            items = sorted(data.items(), key=lambda kv: kv[1].get("updatedAt", ""))[-5000:]
            data = dict(items)
        atomic_write_json(path, data)
    except Exception as exc:
        print(f"[STATE] update failed channel={channel_uuid} msg={feishu_msg_id}: {exc}")


def ocr_retry_outbox_path(channel_uuid):
    return STATE_DIR / f"ocr_retry_outbox_{safe_state_key(channel_uuid)}.json"


def save_ocr_retry_outbox(channel_uuid, entries):
    if not channel_uuid:
        return
    path = ocr_retry_outbox_path(channel_uuid)
    if not entries:
        remove_if_exists(path)
        return
    try:
        atomic_write_json(path, entries)
    except Exception as exc:
        print(f"[OCR][retry] outbox save failed: {exc}")


def drop_ocr_zombies(entries):
    keep, dropped = [], 0
    for item in entries:
        if isinstance(item, dict) and int(item.get("attempts") or 0) >= 100:
            dropped += 1
        else:
            keep.append(item)
    return keep, dropped


def load_ocr_retry_outbox(channel_uuid):
    if not channel_uuid:
        return []
    path = ocr_retry_outbox_path(channel_uuid)
    data = read_json(path, [])
    if not isinstance(data, list):
        return []
    keep, dropped = drop_ocr_zombies(data)
    if dropped:
        print(f"[OCR][retry] dropped {dropped} zombie image(s) (attempts>=100)")
        save_ocr_retry_outbox(channel_uuid, keep)
    return keep


def cleanup_zombie_ocr_outboxes():
    cleaned_total = 0
    for path in STATE_DIR.glob("ocr_retry_outbox_*.json"):
        data = read_json(path, [])
        if not isinstance(data, list):
            continue
        keep, dropped = drop_ocr_zombies(data)
        if dropped:
            cleaned_total += dropped
            try:
                atomic_write_json(path, keep)
                print(f"[OCR] cleanup {dropped} zombie(s) from {path.name}")
            except Exception as exc:
                print(f"[OCR] cleanup write failed for {path.name}: {exc}")
    if cleaned_total:
        print(f"[OCR] cleanup total: {cleaned_total} zombie(s) discarded across all channels")
