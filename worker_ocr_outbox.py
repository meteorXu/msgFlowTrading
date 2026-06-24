"""OCR retry outbox merge and persistence helpers."""


def ocr_retry_entry_key(entry):
    if not isinstance(entry, dict):
        return None
    return entry.get("imageKey")


def merge_ocr_retry_entries(*groups):
    """Merge entries by imageKey while preserving first-seen order."""
    by_key = {}
    order = []
    for group in groups:
        for entry in group or []:
            key = ocr_retry_entry_key(entry)
            if not key:
                continue
            if key not in by_key:
                order.append(key)
            by_key[key] = {**by_key.get(key, {}), **entry}
    return [by_key[key] for key in order]


def enqueue_ocr_retry_entries(channel_uuid, entries, load_outbox, save_outbox):
    """Append OCR retry entries into a channel outbox, deduping by imageKey."""
    if not channel_uuid or not entries:
        return {"added": 0, "pending": None}

    current = load_outbox(channel_uuid)
    merged = merge_ocr_retry_entries(current, entries)

    current_keys = {
        key for key in (ocr_retry_entry_key(entry) for entry in current or []) if key
    }
    added = sum(
        1
        for entry in entries or []
        if (key := ocr_retry_entry_key(entry)) and key not in current_keys
    )

    save_outbox(channel_uuid, merged)
    return {"added": added, "pending": len(merged)}


def save_ocr_retry_outbox_preserving_new(
    channel_uuid,
    original_queue,
    desired_entries,
    load_outbox,
    save_outbox,
):
    """Save processed retry state without dropping entries queued concurrently."""
    original_keys = {
        key for key in (ocr_retry_entry_key(entry) for entry in original_queue or []) if key
    }
    latest = load_outbox(channel_uuid)
    concurrent_new = [
        entry
        for entry in latest
        if ocr_retry_entry_key(entry) and ocr_retry_entry_key(entry) not in original_keys
    ]
    merged = merge_ocr_retry_entries(desired_entries, concurrent_new)
    save_outbox(channel_uuid, merged)
    return {"preserved": len(concurrent_new), "entries": merged}
