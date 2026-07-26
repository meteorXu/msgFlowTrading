"""Pure helpers for OCR retry outbox result handling."""

import datetime
import os
import re

from content_filter import clean_text
from ingest_contract import build_ingest_message
from ocr_image_pipeline import has_ocr_text, image_ingest_entry

# 单张图片的最大 OCR 尝试次数。超过即判定为"这张图 OCR 不出来",
# 移出重试循环(交给 exhausted_entries,由 consumer 落终态)。
#
# 为什么必须有上限:原实现每次失败只做 attempts+=1,没有任何封顶,
# 于是上游(SiliconFlow)持续 90s 超时时,同一张图会被无限重投。
# 实测 2026-07-25 当日:111 张不同图片产生 3300 次 primary 调用,
# 单图最高重试 255 次 × 90s ≈ 3.8 小时,队列永远排不空,
# 新图被这些"永远失败的老图"饿死。
OCR_MAX_ATTEMPTS = int(os.environ.get("OCR_MAX_ATTEMPTS", "8"))


def _url_pattern_res(url_patterns):
    return [
        re.compile(r"https?://" + re.escape(pat) + r"[^\s]*")
        for pat in (url_patterns or [])
    ]


def _utc_now_iso():
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def process_ocr_retry_results(batch, retry_results, filters, no_text_marker=None, retry_later_markers=None, now_iso_factory=None, max_attempts=None):
    """Classify OCR retry results and build ingest payloads.

    Returns a dict with:
    - successful_messages: structured /api/ingest messages with image OCR updates
    - successful_ocr_texts: {feishuMsgId: [cleaned OCR text]}
    - still_pending: retry entries with attempts incremented
    - exhausted_entries: entries that hit OCR_MAX_ATTEMPTS (stop retrying)
    - no_text_entries / filtered_entries: terminal drops for state/log updates
    """
    now_iso_factory = now_iso_factory or _utc_now_iso
    kws = (filters or {}).get("keywords")
    url_patterns = (filters or {}).get("url_patterns", [])
    url_pattern_res = _url_pattern_res(url_patterns)

    successful_messages = {}
    successful_ocr_texts = {}
    still_pending = []
    exhausted_entries = []
    no_text_entries = []
    filtered_entries = []
    retry_later_markers = set(retry_later_markers or [])
    max_attempts = int(max_attempts if max_attempts is not None else OCR_MAX_ATTEMPTS)

    for entry in batch:
        image_key = entry.get("imageKey")
        raw = retry_results.get(image_key)

        if no_text_marker is not None and raw == no_text_marker:
            no_text_entries.append(entry)
            continue

        if raw in retry_later_markers:
            still_pending.append(dict(entry))
            continue

        if not has_ocr_text(raw):
            next_entry = dict(entry)
            next_entry["attempts"] = int(next_entry.get("attempts") or 0) + 1
            # 到达上限就不再回队,避免"永远失败的图"无限占用 OCR 配额
            if max_attempts > 0 and next_entry["attempts"] >= max_attempts:
                exhausted_entries.append(next_entry)
            else:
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
        "exhausted_entries": exhausted_entries,
        "no_text_entries": no_text_entries,
        "filtered_entries": filtered_entries,
    }
