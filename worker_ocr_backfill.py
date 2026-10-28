"""Formatting helpers for OCR retry backfill side effects."""

import datetime
import json
import time

from ingest_contract import build_ingest_message
from worker_message_pipeline import normalize_image_placeholder_text


def format_ocr_backfill_time(created_at):
    """Return a local display time for OCR backfill webhook cards."""
    if not created_at:
        return time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        normalized = str(created_at).replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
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
