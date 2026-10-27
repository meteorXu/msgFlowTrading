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


_OCR_OUTBOX_RECOVERY_RE = re.compile(
    r'\{"feishuMsgId":\s*"(?P<feishuMsgId>[^"]+)",\s*'
    r'"messageId":\s*"(?P<messageId>[^"]+)",\s*'
    r'"imageKey":\s*"(?P<imageKey>[^"]+)",\s*'
    r'"content":\s*"(?P<content>.*?)(?:"?,\s*"createdAt":\s*"(?P<createdAt>[^"]+)",\s*'
    r'"attempts":\s*(?P<attempts>-?\d+)\s*\})',
    re.DOTALL,
)


def _decode_jsonish_string(value):
    if value is None:
        return ""
    try:
        return json.loads(f'"{value}"')
    except Exception:
        return value


def _backup_corrupt_state_file(path, raw):
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = path.with_name(f"{path.name}.corrupt.{stamp}")
    try:
        backup.write_text(raw, encoding="utf-8")
        return backup.name
    except Exception as exc:
        print(f"[STATE] corrupt backup failed path={path.name}: {exc}")
        return None


def _recover_ocr_outbox_entries(path, label):
    raw = path.read_text(encoding="utf-8-sig")
    recovered = []
    for match in _OCR_OUTBOX_RECOVERY_RE.finditer(raw):
        recovered.append({
            "feishuMsgId": match.group("feishuMsgId"),
            "messageId": match.group("messageId"),
            "imageKey": match.group("imageKey"),
            "content": _decode_jsonish_string(match.group("content")),
            "createdAt": match.group("createdAt"),
            "attempts": int(match.group("attempts")),
        })
    if not recovered:
        print(f"[{label}] outbox corrupt and unrecoverable file={path.name}")
        return []
    backup_name = _backup_corrupt_state_file(path, raw)
    extra = f" backup={backup_name}" if backup_name else ""
    print(f"[{label}] recovered {len(recovered)} entry(s) from corrupt outbox file={path.name}{extra}")
    return recovered


def _load_ocr_outbox(path, label):
    if not path.exists():
        return [], False
    raw = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw)
    except Exception as exc:
        print(f"[{label}] outbox parse failed file={path.name}: {exc}")
        return _recover_ocr_outbox_entries(path, label), True
    if isinstance(data, list):
        return data, False
    print(f"[{label}] outbox ignored non-list payload file={path.name}")
    return [], False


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


def ocr_failed_outbox_path(channel_uuid):
    return STATE_DIR / f"ocr_failed_outbox_{safe_state_key(channel_uuid)}.json"


def list_ocr_retry_outbox_channels():
    prefix = "ocr_retry_outbox_"
    suffix = ".json"
    channels = []
    for path in STATE_DIR.glob(f"{prefix}*{suffix}"):
        name = path.name
        if not name.startswith(prefix) or not name.endswith(suffix):
            continue
        channel_uuid = name[len(prefix):-len(suffix)]
        if channel_uuid:
            channels.append(channel_uuid)
    return sorted(set(channels))


def list_ocr_failed_outbox_channels():
    prefix = "ocr_failed_outbox_"
    suffix = ".json"
    channels = []
    for path in STATE_DIR.glob(f"{prefix}*{suffix}"):
        name = path.name
        if not name.startswith(prefix) or not name.endswith(suffix):
            continue
        channel_uuid = name[len(prefix):-len(suffix)]
        if channel_uuid:
            channels.append(channel_uuid)
    return sorted(set(channels))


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


def save_ocr_failed_outbox(channel_uuid, entries):
    if not channel_uuid:
        return
    path = ocr_failed_outbox_path(channel_uuid)
    if not entries:
        remove_if_exists(path)
        return
    try:
        atomic_write_json(path, entries)
    except Exception as exc:
        print(f"[OCR][failed] outbox save failed: {exc}")


def drop_ocr_zombies(entries):
    keep, dropped = [], 0
    for item in entries:
        if isinstance(item, dict) and int(item.get("attempts") or 0) >= 100:
            dropped += 1
        else:
            keep.append(item)
    return keep, dropped


def _parse_ocr_entry_time(value):
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def drop_expired_ocr_entries(entries, now=None, max_age_days=7):
    """Split entries whose source message is older than the OCR retention window.

    Entries with missing or malformed timestamps are retained deliberately: an
    unknown age must not turn into an irreversible data discard.
    """
    try:
        age_days = float(max_age_days)
    except (TypeError, ValueError):
        age_days = 7.0
    if age_days < 0:
        age_days = 0.0
    current = now or datetime.datetime.now(datetime.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.timezone.utc)
    cutoff = current.astimezone(datetime.timezone.utc) - datetime.timedelta(days=age_days)

    keep, expired = [], []
    for entry in entries or []:
        created_at = _parse_ocr_entry_time(entry.get("createdAt")) if isinstance(entry, dict) else None
        if created_at is not None and created_at < cutoff:
            expired.append(entry)
        else:
            keep.append(entry)
    return keep, expired


def load_ocr_retry_outbox(channel_uuid):
    if not channel_uuid:
        return []
    path = ocr_retry_outbox_path(channel_uuid)
    data, recovered = _load_ocr_outbox(path, "OCR][retry")
    if recovered and data:
        save_ocr_retry_outbox(channel_uuid, data)
    if not isinstance(data, list):
        return []
    keep, dropped = drop_ocr_zombies(data)
    if dropped:
        print(f"[OCR][retry] dropped {dropped} zombie image(s) (attempts>=100)")
        save_ocr_retry_outbox(channel_uuid, keep)
    return keep


def load_ocr_failed_outbox(channel_uuid):
    if not channel_uuid:
        return []
    path = ocr_failed_outbox_path(channel_uuid)
    data, recovered = _load_ocr_outbox(path, "OCR][failed")
    if recovered and data:
        save_ocr_failed_outbox(channel_uuid, data)
    if isinstance(data, list):
        return data
    return []


def cleanup_zombie_ocr_outboxes():
    cleaned_total = 0
    for prefix in ("ocr_retry_outbox_", "ocr_failed_outbox_"):
        for path in STATE_DIR.glob(f"{prefix}*.json"):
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
