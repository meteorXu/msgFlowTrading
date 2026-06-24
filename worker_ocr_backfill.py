"""Formatting helpers for OCR retry backfill side effects."""

import datetime
import json
import time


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


def log_msg_id(value):
    """Format message ids for diagnostics without truncating them."""
    return str(value or "<missing>")
