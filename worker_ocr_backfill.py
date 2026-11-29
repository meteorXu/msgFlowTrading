"""Formatting helpers for OCR retry backfill side effects."""

import datetime
import json
import time

from ingest_contract import build_ingest_message
from worker_message_pipeline import normalize_image_placeholder_text


# 北京时间固定 +08:00。中国自 1991 年起不再使用夏令时，固定偏移量即为准确值，
# 且不依赖 tzdata（Windows 上没有 IANA 时区库）。
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))


def format_ocr_backfill_time(created_at):
    """Return a Beijing display time for OCR backfill webhook cards.

    固定按 Asia/Shanghai 换算，不能用 astimezone() —— 那是宿主机本地时区。
    采集 worker 以 systemd 跑在宿主机上，宿主机时区不保证是北京时间
    （服务器可能在 UTC 或 JST），用本地时区会让 OCR 回填时间整体偏移 8 小时。
    """
    if not created_at:
        return datetime.datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
    try:
        normalized = str(created_at).replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(created_at)


def coerce_ingest_images(value):
    """Normalize an ingest message images value to a list of image dicts."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, str) and value:
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
        except Exception:
            return []
    return []


def build_failed_status_ingest_messages(entries):
    """Group terminal image failures into idempotent Web ingest updates."""
    messages_by_id = {}
    for entry in entries or []:
        msg_id = str(entry.get("feishuMsgId") or "").strip()
        image_key = str(entry.get("imageKey") or "").strip()
        content = str(entry.get("content") or "")
        if not msg_id or not image_key:
            continue
        content = normalize_image_placeholder_text(content)
        status = str(entry.get("terminalReason") or "failed")
        if status not in {"resource_deleted", "resource_permission_failed"}:
            status = "failed"
        payload = messages_by_id.setdefault(
            msg_id,
            build_ingest_message(
                msg_id,
                content,
                entry.get("createdAt") or "",
                images=[],
                ingested_at=entry.get("ingestedAt"),
            ),
        )
        payload["images"].append({
            "imageKey": image_key,
            "ocrText": "",
            "ocrStatus": status,
        })
    return list(messages_by_id.values())


def log_msg_id(value):
    """Format message ids for diagnostics without truncating them."""
    return str(value or "<missing>")
