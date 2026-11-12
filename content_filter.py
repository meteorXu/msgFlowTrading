#!/usr/bin/env python3
"""Content cleaning and paragraph splitting helpers for msgflow worker."""

import html
import re


SYR_PNG_NOISE_RE = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+Administrator[\\/]+Desktop[\\/]+syr\.png",
    re.IGNORECASE,
)

OCR_NOISE_RE = re.compile(r"图片中没有文字|该图片中没有文字")
PHONE_RE = re.compile(r"\b1[3-9]\d{9}\b")
DEFAULT_NOISE_KEYWORDS = (
    "\u4e00\u624b\u8ba2\u9605",
    "\u6d88\u606f\u5185\u5bb9",
)
PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n+")
QUOTE_SEPARATOR_RE = re.compile(r"(\n|\r\n|\r)\s*-{3,}\s*(\n|\r\n|\r)")
PROMO_PLANT_ACCOUNT_RE = re.compile(
    r"(?:加|添加|联系|防断更\s*\+?)?\s*(?:大小植物|小植物|大植物|植物)\s*(?:微信|vx|v信|VX|V信)\s*[：:]?\s*[A-Za-z0-9_-]*",
    re.IGNORECASE,
)
PROMO_ACCOUNT_RE = re.compile(
    r"(?:加|添加|联系)\s*(?:微信|vx|v信|VX|V信)\s*[：:]?\s*[A-Za-z0-9_-]{4,}",
    re.IGNORECASE,
)
PROMO_ID_RE = re.compile(r"(?i)\b[1I]D\s*[：:]?\s*\d{4,}\b")
PROMO_PRP_RE = re.compile(r"prp\d*", re.IGNORECASE)
PROMO_FRAGMENT_RE = re.compile(
    r"(?:加|添加)?(?:大小植物|小植物|大植物|植物)?微(?:信|微)?(?=$|[\s：:，,。.!?？；;、])"
)
PROMO_PLANT_RE = re.compile(r"(?:大小植物|小植物|大植物|植物)微(?:信|微)?\s*[：:]?")
PROMO_WX_RE = re.compile(r"微信\s*[：:][A-Za-z0-9]*")
PROMO_VX_RE = re.compile(r"(?i)(?:vx|v信)\s*[：:]")
NOISE_ONLY_LINE_RE = re.compile(r"(?i)^\s*(?:加|添加|[1I]D\s*[：:]?)\s*$")


HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HTML_DROP_BLOCK_RE = re.compile(
    r"<(?:script|style|noscript|template|svg|iframe|object|textarea)\b[^>]*>.*?</(?:script|style|noscript|template|svg|iframe|object|textarea)\s*>",
    re.IGNORECASE | re.DOTALL,
)
HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE | re.DOTALL)
HTML_BREAK_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
HTML_BLOCK_OPEN_RE = re.compile(
    r"<(?:address|article|aside|blockquote|dd|div|dl|dt|figcaption|figure|footer|"
    r"h[1-6]|header|hr|li|main|nav|ol|p|pre|section|table|tbody|td|tfoot|th|thead|tr|ul)"
    r"\b[^>]*>",
    re.IGNORECASE | re.DOTALL,
)
HTML_BLOCK_CLOSE_RE = re.compile(
    r"</(?:address|article|aside|blockquote|dd|div|dl|dt|figcaption|figure|footer|"
    r"h[1-6]|header|hr|li|main|nav|ol|p|pre|section|table|tbody|td|tfoot|th|thead|tr|ul)\s*>",
    re.IGNORECASE,
)
HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>", re.IGNORECASE | re.DOTALL)
HTML_ANCHOR_OPEN_RE = re.compile(r"<a\b([^>]*)>", re.IGNORECASE | re.DOTALL)
HTML_HREF_RE = re.compile(r"\bhref\s*=\s*(['\"])(.*?)\1", re.IGNORECASE | re.DOTALL)
HTML_SELF_CLOSING_RE = re.compile(r"<([A-Za-z][\w:-]*)\b([^>]*)/\s*>", re.IGNORECASE | re.DOTALL)


def _is_regex(s):
    return s[0:1] in ("^", "(", "[") or s.startswith(("\\d", "\\w", "\\s", "\\b"))


def _anchor_to_text(match):
    attrs = match.group(1) or ""
    href_match = HTML_HREF_RE.search(attrs)
    if not href_match:
        return ""
    return f" {_decode_embedded_attribute(href_match.group(2))} "


def _decode_embedded_attribute(value):
    decoded = html.unescape(value)
    try:
        from urllib.parse import unquote

        return unquote(decoded)
    except Exception:
        return decoded


def _self_closing_tag_to_text(match):
    if match.group(1).lower() == "img":
        return ""
    attrs = match.group(2) or ""
    semantic_match = re.search(
        r"\b(?:title|alt|label|text|value)\s*=\s*(['\"])(.*?)\1",
        attrs,
        re.IGNORECASE | re.DOTALL,
    )
    href_match = HTML_HREF_RE.search(attrs)
    semantic_value = semantic_match.group(2) if semantic_match else (href_match.group(2) if href_match else "")
    return f" {_decode_embedded_attribute(semantic_value)} " if semantic_value else ""


def sanitize_html_text(content):
    """Keep readable text while removing HTML/CSS presentation markup."""
    text = str(content or "").replace("\r\n", "\n").replace("\r", "\n")

    # Decode escaped tags first, then run the same stripping pass again.
    for _ in range(2):
        text = html.unescape(text)
        text = HTML_COMMENT_RE.sub("", text)
        text = HTML_DROP_BLOCK_RE.sub("", text)
        text = HTML_IMAGE_RE.sub("", text)
        text = HTML_BREAK_RE.sub("\n", text)
        text = HTML_BLOCK_OPEN_RE.sub("\n", text)
        text = HTML_BLOCK_CLOSE_RE.sub("\n", text)
        text = HTML_ANCHOR_OPEN_RE.sub(_anchor_to_text, text)
        text = HTML_SELF_CLOSING_RE.sub(_self_closing_tag_to_text, text)
        text = HTML_TAG_RE.sub("", text)

    text = html.unescape(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _keyword_variants(keyword):
    variants = [keyword]
    if "\\+" in keyword:
        variants.append(keyword.replace("\\+", "+"))
    if "\\" in keyword:
        variants.append(keyword.replace("\\", ""))
    seen = set()
    for item in variants:
        if item and item not in seen:
            seen.add(item)
            yield item


def _normalize_keywords(kws):
    if isinstance(kws, str):
        return [kws] if kws else []
    if isinstance(kws, (list, tuple, set)):
        return [keyword for keyword in kws if isinstance(keyword, str) and keyword]
    return []


def contains_any_keyword(content, kws):
    text = sanitize_html_text(content)
    for keyword in _normalize_keywords(kws):
        if keyword.startswith("regex:"):
            pattern = keyword[len("regex:"):]
        elif _is_regex(keyword):
            pattern = keyword
        else:
            if any(variant in text for variant in _keyword_variants(keyword)):
                return True
            continue
        try:
            if re.search(pattern, text):
                return True
        except re.error:
            continue
    return False


# 清洗规则里有电话号码(1[3-9] 开头 11 位)和一批关键词(比如 "/n"),
# 它们会命中 URL **内部** —— "https://x.com/news" 里的 "/n" 就被吃掉了,
# 链接直接变形,甚至整条链接被拆散。
# 链接必须原样保留,所以清洗之前先把 URL 挪成一个占位符,清洗完再换回来。
_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？；、）】]+")
_URL_PLACEHOLDER = "§url{}§"


def _protect_urls(text):
    """把 URL 换成占位符。返回 (占位后的文本, 原 URL 列表)。"""
    if not text:
        return text, []
    urls = []

    def _repl(match):
        urls.append(match.group(0))
        return _URL_PLACEHOLDER.format(len(urls) - 1)

    return _URL_RE.sub(_repl, text), urls


def _restore_urls(text, urls):
    """把占位符换回原 URL。"""
    if not urls:
        return text
    for index, url in enumerate(urls):
        text = text.replace(_URL_PLACEHOLDER.format(index), url)
    # 万一有占位符漏了(理论上不该发生),宁可少一个字也别把占位符存进库
    return re.sub(_URL_PLACEHOLDER.format(r"\d+"), "", text)


def clean_text(content, kws=None):
    """Apply text cleanup while preserving all valid URLs.

    曾经这里有"按域名/短链过滤 URL"的行为(参数 url_patterns / url_pattern_res)。
    那套过滤早已停用,现在连参数都不再保留 —— ingest 一律保留所有链接,
    唯一的判断是"这是不是一个 URL"(见 message_parser.extract_urls)。
    """
    # 链接先挪出去 —— 后面这些规则一个都不许碰它
    content, _urls = _protect_urls(content)
    content = sanitize_html_text(content)
    """过滤关键词、URL、OCR 失效提示和手机号,返回干净文本"""
    content = OCR_NOISE_RE.sub("", content)
    content = SYR_PNG_NOISE_RE.sub("", content)
    content = PROMO_PLANT_ACCOUNT_RE.sub("", content)
    content = PROMO_ACCOUNT_RE.sub("", content)
    content = PROMO_ID_RE.sub("", content)
    content = PROMO_PRP_RE.sub("", content)
    content = PROMO_VX_RE.sub("", content)
    content = PROMO_FRAGMENT_RE.sub("", content)
    content = PROMO_PLANT_RE.sub("", content)
    content = PROMO_WX_RE.sub("", content)

    all_keywords = list(DEFAULT_NOISE_KEYWORDS) + _normalize_keywords(kws)
    for k in sorted((k for k in all_keywords if isinstance(k, str)), key=len, reverse=True):
        if k.startswith("regex:"):
            try:
                content = re.sub(k[len("regex:"):], "", content)
            except re.error:
                pass
        elif _is_regex(k):
            content = re.sub(k, "", content)
        else:
            for variant in _keyword_variants(k):
                content = content.replace(variant, "")

    content = PHONE_RE.sub("****_mask****", content)
    content = "\n".join(
        line for line in content.splitlines() if not NOISE_ONLY_LINE_RE.fullmatch(line)
    )
    # 链接原样放回去
    content = _restore_urls(content, _urls)
    return content.strip()


def split_paragraphs(text):
    """按空行切分文本,返回段落列表(去除空段落)"""
    text = QUOTE_SEPARATOR_RE.sub(r" \2", text)
    parts = PARAGRAPH_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p.strip()]
