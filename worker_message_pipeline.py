"""Pure helpers for per-message processing in msgflow_worker."""

import re

from message_parser import (
    append_link,
    extract_urls,
    is_filtered_link,
)
from ocr_image_pipeline import has_ocr_text, image_ingest_entry, normalize_ocr_text

TEXT_SELF_SUFFICIENT_PATTERNS = (
    r"https?://",
    r"缃戠洏",
    r"鎻愬彇鐮?",
    r"瀵嗙爜\s*[:锛歖]",
    r"浜岀淮鐮?",
)
TIME_HEAD_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[^\d]\d{2}:\d{2}(?::\d{2})?\b")


def text_self_sufficient(content):
    """Return true when text already contains enough information to skip OCR retry."""
    if not content:
        return False
    if len(content) < 15:
        return False
    return any(re.search(pattern, content) for pattern in TEXT_SELF_SUFFICIENT_PATTERNS)


def message_has_time_head(content):
    """Return true when a paragraph already includes a date-time head."""
    return bool(content and TIME_HEAD_RE.search(content))


def build_final_message_text(raw_text, image_keys, image_ocr_results):
    parts = []
    if raw_text:
        parts.append(raw_text)

    has_meaningful_ocr = any(has_ocr_text(text) for text in image_ocr_results.values())
    if has_meaningful_ocr:
        for image_key in image_keys:
            ocr_text = normalize_ocr_text(image_ocr_results.get(image_key))
            if ocr_text:
                parts.append(ocr_text)

    return "\n".join(parts).strip()


def collect_ingest_links(raw_links, clean_text, seen_urls, url_pattern_res):
    urls_in_clean = extract_urls(clean_text)
    seen_urls_changed = False
    for url in urls_in_clean:
        if url not in seen_urls:
            seen_urls.add(url)
            seen_urls_changed = True

    ingest_links = [
        entry for entry in raw_links
        if not is_filtered_link(entry.get("url", ""), url_pattern_res)
    ]
    ingest_link_seen = {entry.get("url") for entry in ingest_links}
    for url in urls_in_clean:
        append_link(url, ingest_links, ingest_link_seen, source="clean_text")

    return ingest_links, len(urls_in_clean), seen_urls_changed


def build_image_ingest_entries(image_keys, ocr_retry_enabled, image_ocr_results):
    if not image_keys:
        return None
    return [
        (
            {"imageKey": image_key, "ocrText": "", "ocrStatus": "pending"}
            if ocr_retry_enabled
            else image_ingest_entry(image_key, image_ocr_results.get(image_key))
        )
        for image_key in image_keys
    ]


def build_failed_ocr_retry_entries(
    message_id,
    image_keys,
    image_ocr_results,
    content,
    created_at_iso,
    ocr_retry_enabled,
    is_text_self_sufficient=text_self_sufficient,
):
    if not ocr_retry_enabled:
        return [], 0

    failed_entries = []
    skipped_self_sufficient = 0
    for image_key in image_keys:
        ocr_text = image_ocr_results.get(image_key)
        if has_ocr_text(ocr_text):
            continue
        if is_text_self_sufficient(content):
            skipped_self_sufficient += 1
            continue
        failed_entries.append({
            "feishuMsgId": message_id,
            "messageId": message_id,
            "imageKey": image_key,
            "content": content,
            "createdAt": created_at_iso,
            "attempts": 0,
        })

    return failed_entries, skipped_self_sufficient
