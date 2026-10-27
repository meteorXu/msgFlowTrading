"""Pure helpers for per-message processing in msgflow_worker."""

import datetime
import re
import time

from ingest_contract import build_ingest_message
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
BAIDU_PAN_RE = re.compile(r"(?:https?://)?pan\.baidu\.com/[^\s]*", re.IGNORECASE)
VIP_PUBLISH_GROUP_RE = re.compile("VIP\u4fe1\u606f\u53d1\u5e03\u7fa4", re.IGNORECASE)

FEISHU_PLACEHOLDER = "\u8bf7\u5347\u7ea7\u81f3\u6700\u65b0\u7248\u672c\u5ba2\u6237\u7aef\uff0c\u4ee5\u67e5\u770b\u5185\u5bb9"
IMAGE_PLACEHOLDER = "\u56fe\u7247"

def is_feishu_placeholder(text):
    return bool(text and text.strip() in {FEISHU_PLACEHOLDER, IMAGE_PLACEHOLDER})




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


def message_matches_filter_content(content, filter_content):
    """Return whether content passes a configured prefix filter."""
    if not filter_content:
        return True
    if not content:
        return False
    if isinstance(filter_content, list):
        return any(content.startswith(prefix) for prefix in filter_content)
    return content.startswith(filter_content)


def active_url_filter_patterns(url_patterns):
    """Keep Baidu Pan URLs even when stale runtime config lists that domain."""
    active = []
    for pattern in url_patterns or []:
        value = str(pattern).strip().lower()
        host = re.sub(r"^https?://", "", value)
        host = host.split("/", 1)[0].split(":", 1)[0]
        host = host[4:] if host.startswith("www.") else host
        if host == "pan.baidu.com" or host.endswith(".pan.baidu.com"):
            continue
        active.append(pattern)
    return active


def contains_baidu_pan_content(content, raw_links=None):
    """Return true when message text or raw link payload contains pan.baidu.com."""
    if content and BAIDU_PAN_RE.search(str(content)):
        return True
    for entry in raw_links or []:
        url = entry.get("url") if isinstance(entry, dict) else entry
        if url and BAIDU_PAN_RE.search(str(url)):
            return True
    return False


def build_baidu_pan_notify_text(group_name, msg_id, content=None, raw_links=None, image_key=None, ocr_text=None):
    """Build the notify-only message for pan.baidu.com content."""
    parts = [
        "pan.baidu.com notify-only",
        group_name or "unknown",
        f"msg_id={msg_id}",
    ]
    if image_key:
        parts.append(f"image_key={image_key}")
    if content:
        parts.append(f"content:\n{content}")
    link_urls = []
    for entry in raw_links or []:
        url = entry.get("url") if isinstance(entry, dict) else entry
        if url:
            link_urls.append(str(url).strip())
    if link_urls:
        parts.append("raw_links:\n" + "\n".join(link_urls))
    if ocr_text:
        parts.append(f"ocr_text:\n{ocr_text}")
    return "\n\n".join(parts)


def contains_vip_publish_group_content(content):
    """Return true when cleaned text contains the configured VIP publish-group marker."""
    return bool(content and VIP_PUBLISH_GROUP_RE.search(str(content)))


def has_structured_message_payload(image_keys, raw_links):
    """Return true when a message has structured image or link payload."""
    return bool(image_keys or raw_links)


def should_skip_empty_raw_message(final_text, image_keys, raw_links):
    """Return true when a fetched message has no text, images, or links."""
    return not final_text and not has_structured_message_payload(image_keys, raw_links)


def should_discard_empty_clean_message(clean_text, image_keys, raw_links):
    """Return true when cleaning removed all text and no structured payload remains."""
    return not clean_text and not has_structured_message_payload(image_keys, raw_links)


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


def message_created_at_iso(create_time, now_seconds=None, card_time=None):
    """Convert a card-local timestamp or Feishu millisecond time into UTC ISO."""
    if card_time:
        try:
            local_time = datetime.datetime.strptime(card_time, "%Y-%m-%d %H:%M:%S")
            shanghai = datetime.timezone(datetime.timedelta(hours=8))
            return local_time.replace(tzinfo=shanghai).astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (TypeError, ValueError):
            pass
    ts_sec = int(create_time) // 1000 if create_time and str(create_time).isdigit() else int(now_seconds or time.time())
    return datetime.datetime.fromtimestamp(ts_sec, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_message_ingest_payload(
    message_id,
    content,
    create_time,
    image_keys,
    ocr_retry_enabled,
    image_ocr_results,
    ingest_links,
    now_seconds=None,
    card_time=None,
):
    """Build the structured /api/ingest message payload for one Feishu message."""
    created_at_iso = message_created_at_iso(
        create_time, now_seconds=now_seconds, card_time=card_time
    )
    image_entries = build_image_ingest_entries(image_keys, ocr_retry_enabled, image_ocr_results)
    payload = build_ingest_message(
        message_id,
        content,
        created_at_iso,
        images=image_entries,
        links=ingest_links if ingest_links else None,
    )
    return payload, created_at_iso, image_entries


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
