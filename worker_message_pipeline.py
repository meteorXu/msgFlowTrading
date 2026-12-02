"""Pure helpers for per-message processing in msgflow_worker."""

import datetime
import re
import time

from ingest_contract import build_ingest_message
from message_parser import (
    append_link,
    extract_urls,
)
from ocr_image_pipeline import has_ocr_text, image_ingest_entry, normalize_ocr_text

TEXT_SELF_SUFFICIENT_PATTERNS = (
    r"https?://",
    r"网盘",
    r"提取码",
    r"密码\s*[:：]",
    r"二维码",
)
TIME_HEAD_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[^\d]\d{2}:\d{2}(?::\d{2})?\b")
BAIDU_PAN_RE = re.compile(r"(?:https?://)?pan\.baidu\.com/[^\s]*", re.IGNORECASE)
VIP_PUBLISH_GROUP_RE = re.compile("VIP\u4fe1\u606f\u53d1\u5e03\u7fa4", re.IGNORECASE)

FEISHU_PLACEHOLDER = "\u8bf7\u5347\u7ea7\u81f3\u6700\u65b0\u7248\u672c\u5ba2\u6237\u7aef\uff0c\u4ee5\u67e5\u770b\u5185\u5bb9"
IMAGE_PLACEHOLDER = "\u56fe\u7247"
IMAGE_PLACEHOLDER_LINE_RE = re.compile(
    r"^\s*(?:"
    r"\u56fe\u7247"
    r"|\u3010[^\u3011\r\n]+\u3011\s*[:\uff1a]\s*\u56fe\u7247"
    r"|[^\r\n:：\[\]【】]{1,80}\s*[:\uff1a]\s*\u56fe\u7247"
    r"|[^\r\n]{1,80}[\]】）)]\s*\u56fe\u7247"
    r")\s*$"
)


def is_feishu_placeholder(text):
    if not text:
        return False
    stripped = text.strip()
    if stripped == FEISHU_PLACEHOLDER:
        return True
    lines = [line for line in stripped.splitlines() if line.strip()]
    return bool(lines) and all(IMAGE_PLACEHOLDER_LINE_RE.fullmatch(line) for line in lines)


def normalize_image_placeholder_text(text):
    """Remove standalone image placeholder lines while preserving real prose."""
    if not text:
        return text
    if str(text).strip() == FEISHU_PLACEHOLDER:
        return ""
    lines = [line for line in str(text).splitlines() if not IMAGE_PLACEHOLDER_LINE_RE.fullmatch(line)]
    return "\n".join(lines).strip()


# 「一张图片」「这幅图片」这种量词搭配 —— 行尾的「图片」是正常中文，不能删。
IMAGE_PLACEHOLDER_WORD_GUARDS = ("张", "个", "幅", "份", "些", "这", "那", "一", "两", "几")


def strip_inline_image_placeholders(text, has_images: bool):
    """去掉正文里**行尾**的「图片」占位符。

    飞书渲染一张图时，会把占位文字「图片」插在图所在的位置 —— 常常是**追加在
    一行文字的末尾**（和文字同一行），而不是单独占一行。
    整行占位符由 normalize_image_placeholder_text 处理，这里管同行那种。

    只有这条消息**确实带图**时才删：否则「他给我发了一张图片」这种正常中文
    会被误删。量词搭配（「一张图片」）也不删。

    为什么要清：采集端**第一次入库**时正文原样写入，OCR 完成后 Web 只更新
    图片行、不重写正文 —— 于是这个占位符会一直留在库里并展示出来
    （2026-12-02 实测近 7 天 3,018 条消息带这个占位符）。
    """
    if not text or not has_images:
        return text
    out = []
    for line in str(text).splitlines():
        stripped = line.rstrip()
        if stripped.endswith(IMAGE_PLACEHOLDER):
            head = stripped[: -len(IMAGE_PLACEHOLDER)].rstrip()
            if not head or head[-1] not in IMAGE_PLACEHOLDER_WORD_GUARDS:
                stripped = head
        out.append(stripped)
    return "\n".join(out).strip()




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


def collect_ingest_links(raw_links, clean_text, raw_text=None):
    """收集这条消息的链接。

    链接清单不能只看清洗后的正文 —— 清洗规则(电话号码、关键词)有可能
    把 URL 改过样,那就等于把链接弄丢了。所以原文也要扫一遍:
    清洗后的用来兜底,原文里的用来保证链接原样入库。
    """
    urls_in_clean = extract_urls(clean_text)
    urls_in_raw = extract_urls(raw_text) if raw_text else []
    ingest_links = list(raw_links or [])
    ingest_link_seen = {entry.get("url") for entry in ingest_links}
    # 原文里的链接先入 —— 它是未被清洗规则动过的那一份
    for url in urls_in_raw:
        append_link(url, ingest_links, ingest_link_seen, source="raw_text")
    for url in urls_in_clean:
        append_link(url, ingest_links, ingest_link_seen, source="clean_text")

    return ingest_links, len(urls_in_raw) + len(urls_in_clean)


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


def current_utc_iso(now_seconds=None):
    """Return the crawler observation instant as UTC ISO-8601."""
    ts_sec = float(now_seconds) if now_seconds is not None else time.time()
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
    ingested_at=None,
):
    """Build the structured /api/ingest message payload for one Feishu message."""
    created_at_iso = message_created_at_iso(
        create_time, now_seconds=now_seconds, card_time=card_time
    )
    ingested_at_iso = ingested_at or current_utc_iso(now_seconds=now_seconds)
    image_entries = build_image_ingest_entries(image_keys, ocr_retry_enabled, image_ocr_results)
    payload = build_ingest_message(
        message_id,
        content,
        created_at_iso,
        images=image_entries,
        links=ingest_links if ingest_links else None,
        ingested_at=ingested_at_iso,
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
    ingested_at=None,
):
    if not ocr_retry_enabled:
        return [], 0

    failed_entries = []
    skipped_self_sufficient = 0
    # 「正文已经带链接了，不用再认图」这个跳过，**只在单图消息上成立**。
    # 2026-11-30 实测：一条消息带两张图（一张早已被删除的旧图 + 一张内容截图），
    # 正文里带了链接 → 整条消息的图都被跳过 → 那张内容截图永远没被识别，
    # 库里一直 pending。多图消息里，正文带链接不代表图里的内容也在正文里。
    self_sufficient_skip = is_text_self_sufficient(content) and len(image_keys) <= 1
    for image_key in image_keys:
        ocr_text = image_ocr_results.get(image_key)
        if has_ocr_text(ocr_text):
            continue
        if self_sufficient_skip:
            skipped_self_sufficient += 1
            continue
        entry = {
            "feishuMsgId": message_id,
            "messageId": message_id,
            "imageKey": image_key,
            "content": content,
            "createdAt": created_at_iso,
            "attempts": 0,
        }
        if ingested_at:
            entry["ingestedAt"] = ingested_at
        failed_entries.append(entry)

    return failed_entries, skipped_self_sufficient
