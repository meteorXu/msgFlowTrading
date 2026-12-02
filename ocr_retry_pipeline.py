"""Pure helpers for OCR retry outbox result handling."""

import datetime
import os

from content_filter import clean_text, contains_any_keyword
from ingest_contract import build_ingest_message
from ocr_image_pipeline import has_ocr_text, image_ingest_entry
from worker_message_pipeline import (
    collect_ingest_links,
    normalize_image_placeholder_text,
    strip_inline_image_placeholders,
)

# 单张图片的最大 OCR 尝试次数。超过即判定为"这张图 OCR 不出来",
# 移出重试循环(交给 exhausted_entries,由 consumer 落终态)。
#
# 为什么必须有上限:原实现每次失败只做 attempts+=1,没有任何封顶,
# 于是上游(SiliconFlow)持续 90s 超时时,同一张图会被无限重投。
# 实测 2026-07-25 当日:111 张不同图片产生 3300 次 primary 调用,
# 单图最高重试 255 次 × 90s ≈ 3.8 小时,队列永远排不空,
# 新图被这些"永远失败的老图"饿死。
OCR_MAX_ATTEMPTS = int(os.environ.get("OCR_MAX_ATTEMPTS", "8"))


def _utc_now_iso():
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def process_ocr_retry_results(batch, retry_results, filters, no_text_marker=None, retry_later_markers=None, now_iso_factory=None, max_attempts=None, blocked_keywords=None):
    now_iso_factory = now_iso_factory or _utc_now_iso
    kws = (filters or {}).get("keywords")
    successful_messages = {}
    successful_ocr_texts = {}
    still_pending = []
    exhausted_entries = []
    no_text_entries = []
    filtered_entries = []
    keyword_filtered_entries = []
    resource_deleted_entries = []
    resource_permission_failed_entries = []
    retry_later_markers = set(retry_later_markers or [])
    max_attempts = int(max_attempts if max_attempts is not None else OCR_MAX_ATTEMPTS)

    for entry in batch:
        image_key = entry.get("imageKey")
        raw = retry_results.get(image_key)
        if no_text_marker is not None and raw == no_text_marker:
            no_text_entries.append(entry)
            continue
        if raw == "resource_deleted":
            resource_deleted_entries.append({**entry, "terminalReason": raw})
            continue
        if raw == "resource_permission_failed":
            resource_permission_failed_entries.append({**entry, "terminalReason": raw})
            continue
        if raw in retry_later_markers:
            still_pending.append(dict(entry))
            continue
        if not has_ocr_text(raw):
            next_entry = dict(entry)
            next_entry["attempts"] = int(next_entry.get("attempts") or 0) + 1
            if max_attempts > 0 and next_entry["attempts"] >= max_attempts:
                exhausted_entries.append(next_entry)
            else:
                still_pending.append(next_entry)
            continue
        if contains_any_keyword(raw, blocked_keywords):
            keyword_filtered_entries.append(entry)
            continue
        cleaned = clean_text(raw, kws=kws)
        if not cleaned:
            filtered_entries.append(entry)
            continue
        msg_id = entry.get("feishuMsgId")
        normalized_content = normalize_image_placeholder_text(entry.get("content") or "")
        # 这一条本身就是某张图的记录 → 一定有图 → 行尾的「图片」是占位符，清掉。
        normalized_content = strip_inline_image_placeholders(normalized_content, True)
        original_links, _ = collect_ingest_links([], normalized_content)
        payload = successful_messages.setdefault(
            msg_id,
            build_ingest_message(
                msg_id,
                normalized_content,
                entry.get("createdAt") or now_iso_factory(),
                images=[],
                links=original_links if original_links else None,
                ingested_at=entry.get("ingestedAt"),
            ),
        )
        payload["images"].append(image_ingest_entry(image_key, cleaned))
        links, _ = collect_ingest_links(payload.get("links", []), cleaned)
        if links:
            payload["links"] = links
        successful_ocr_texts.setdefault(msg_id, []).append(cleaned)

    return {
        "successful_messages": list(successful_messages.values()),
        "successful_ocr_texts": successful_ocr_texts,
        "still_pending": still_pending,
        "exhausted_entries": exhausted_entries,
        "no_text_entries": no_text_entries,
        "filtered_entries": filtered_entries,
        "keyword_filtered_entries": keyword_filtered_entries,
        "resource_deleted_entries": resource_deleted_entries,
        "resource_permission_failed_entries": resource_permission_failed_entries,
    }
