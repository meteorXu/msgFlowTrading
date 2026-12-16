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


# ---------------------------------------------------------------------------
# The images that are gone at the source.
#
# One picture is carried by 176438 messages in 98 channels, and it was
# deleted at the source. Every new message that carries it queued another OCR
# attempt of a resource that can never be downloaded: 79846 failure events
# for the same key and about 1300 wasted downloads a day.
#
# The web app knows the terminal state, so the worker asks once per batch and
# remembers the answer. A picture that is gone stays gone.
# ---------------------------------------------------------------------------
_TERMINAL_IMAGE_KEYS = set()


def _terminal_image_keys(base_url, token, image_keys, session=None, timeout=(5, 20)):
    """Ask the web app which of these image keys are already terminal."""
    if not base_url or not token or not image_keys:
        return set()
    import requests

    http = session or requests
    try:
        response = http.post(
            f"{base_url}/api/internal/ocr-terminal-keys",
            headers={"Authorization": f"Bearer {token}"},
            json={"imageKeys": list(image_keys)},
            timeout=timeout,
        )
        if response.status_code != 200:
            print(f"[OCR][terminal] lookup failed: HTTP {response.status_code} {response.text[:120]}")
            return set()
        data = response.json()
    except Exception as exc:
        print(f"[OCR][terminal] lookup failed: {exc}")
        return set()
    keys = data.get("terminalImageKeys") or []
    return {key for key in keys if isinstance(key, str) and key}


def filter_terminal_ocr_entries(entries, base_url, token, session=None, timeout=(5, 20)):
    """Drop the entries whose image is already known to be gone at the source."""
    if not entries:
        return entries
    known = {entry.get("imageKey") for entry in entries if isinstance(entry, dict)}
    unknown = {key for key in known if key and key not in _TERMINAL_IMAGE_KEYS}
    if unknown:
        _TERMINAL_IMAGE_KEYS.update(
            _terminal_image_keys(base_url, token, unknown, session=session, timeout=timeout)
        )
    kept = []
    dropped = 0
    for entry in entries:
        key = entry.get("imageKey") if isinstance(entry, dict) else None
        if key and key in _TERMINAL_IMAGE_KEYS:
            dropped += 1
            continue
        kept.append(entry)
    if dropped:
        print(f"[OCR][terminal] skipped {dropped} image(s) that are gone at the source")
    return kept
