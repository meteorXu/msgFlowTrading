"""Pure helpers for per-message processing in msgflow_worker."""

from message_parser import (
    append_link,
    extract_urls,
    is_filtered_link,
)
from ocr_image_pipeline import PLACEHOLDER, image_ingest_entry


def build_final_message_text(raw_text, image_keys, image_ocr_results):
    parts = []
    if raw_text:
        parts.append(raw_text)
    elif image_keys:
        parts.append(PLACEHOLDER)

    has_meaningful_ocr = any(
        text and text != PLACEHOLDER for text in image_ocr_results.values()
    )
    if has_meaningful_ocr:
        for image_key in image_keys:
            ocr_text = image_ocr_results.get(image_key, PLACEHOLDER)
            if ocr_text and ocr_text != PLACEHOLDER:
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
    text_self_sufficient,
):
    if not ocr_retry_enabled:
        return [], 0

    failed_entries = []
    skipped_self_sufficient = 0
    for image_key in image_keys:
        ocr_text = image_ocr_results.get(image_key)
        if ocr_text and ocr_text != PLACEHOLDER:
            continue
        if text_self_sufficient(content):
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
