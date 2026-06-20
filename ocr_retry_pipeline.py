"""Pure helpers for OCR retry outbox result handling."""

import datetime
import re

from content_filter import clean_text
from ingest_contract import build_ingest_message
from ocr_image_pipeline import has_ocr_text, image_ingest_entry


def _url_pattern_res(url_patterns):
    return [
        re.compile(r"https?://" + re.escape(pat) + r"[^\s]*")
        for pat in (url_patterns or [])
    ]


def _utc_now_iso():
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def process_ocr_retry_results(batch, retry_results, filters, no_text_marker=None, now_iso_factory=None):
    """Classify OCR retry results and build ingest payloads.

    Returns a dict with:
    - successful_messages: structured /api/ingest messages with image OCR updates
    - successful_ocr_texts: {feishuMsgId: [cleaned OCR text]}
    - still_pending: retry entries with attempts incremented
    - no_text_entries / filtered_entries: terminal drops for state/log updates
    """
    now_iso_factory = now_iso_factory or _utc_now_iso
    kws = (filters or {}).get("keywords")
    url_patterns = (filters or {}).get("url_patterns", [])
    url_pattern_res = _url_pattern_res(url_patterns)

    successful_messages = {}
    successful_ocr_texts = {}
    still_pending = []
    no_text_entries = []
    filtered_entries = []

    for entry in batch:
        image_key = entry.get("imageKey")
        raw = retry_results.get(image_key)

        if no_text_marker is not None and raw == no_text_marker:
            no_text_entries.append(entry)
            continue

        if not has_ocr_text(raw):
            next_entry = dict(entry)
            next_entry["attempts"] = int(next_entry.get("attempts") or 0) + 1
            still_pending.append(next_entry)
            continue

        cleaned = clean_text(raw, kws=kws, url_patterns=url_patterns, url_pattern_res=url_pattern_res)
        if not cleaned:
            filtered_entries.append(entry)
            continue

        msg_id = entry.get("feishuMsgId")
        payload = successful_messages.setdefault(
            msg_id,
            build_ingest_message(
                msg_id,
                entry.get("content") or "",
                entry.get("createdAt") or now_iso_factory(),
                images=[],
            ),
        )
        payload["images"].append(image_ingest_entry(image_key, cleaned))
        successful_ocr_texts.setdefault(msg_id, []).append(cleaned)

    return {
        "successful_messages": list(successful_messages.values()),
        "successful_ocr_texts": successful_ocr_texts,
        "still_pending": still_pending,
        "no_text_entries": no_text_entries,
        "filtered_entries": filtered_entries,
    }
