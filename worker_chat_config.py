"""Chat task configuration normalization helpers."""

import time


def normalize_worker_chat_ids(raw_chat_ids):
    """Normalize worker task chat_ids while preserving legacy worker behavior.

    The worker historically accepted only list[str | dict]. Strings become
    ``{"chat_id": value}``; dict entries are passed through unchanged; other
    values are ignored.
    """
    if not raw_chat_ids:
        return []

    result = []
    for item in raw_chat_ids:
        if isinstance(item, str):
            result.append({"chat_id": item})
        elif isinstance(item, dict):
            result.append(item)
    return result


def parse_init_time_timestamp(init_time):
    """Parse task init_time into seconds timestamp, preserving worker fallback."""
    if not init_time:
        return None
    try:
        return int(time.mktime(time.strptime(init_time, "%Y-%m-%d %H:%M:%S")))
    except Exception:
        return None


def normalize_ingest_batch_size(cfg, default=20):
    """Return the configured ingest batch size, clamped to at least one."""
    try:
        return max(1, int((cfg or {}).get("msgflowweb_ingest_batch_size") or default))
    except Exception:
        return default
