#!/usr/bin/env python3
"""Content cleaning and paragraph splitting helpers for msgflow worker."""

import re


SYR_PNG_NOISE_RE = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+Administrator[\\/]+Desktop[\\/]+syr\.png",
    re.IGNORECASE,
)

OCR_NOISE_RE = re.compile(r"图片中没有文字|该图片中没有文字")
SHORT_LINK_RE = re.compile(
    r"https?://(?:curl\.so|t\.co|bit\.ly|tinyurl\.com|goo\.gl)/[^\s]*"
)
PHONE_RE = re.compile(r"\b1[3-9]\d{9}\b")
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


def _is_regex(s):
    return s[0:1] in ("^", "(", "[") or s.startswith(("\\d", "\\w", "\\s", "\\b"))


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


def clean_text(content, kws=None, url_patterns=None, url_pattern_res=None):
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

    if kws:
        for k in sorted((k for k in kws if isinstance(k, str)), key=len, reverse=True):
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

    if url_pattern_res:
        for url_re in url_pattern_res:
            content = url_re.sub("", content)
    elif url_patterns:
        for pat in url_patterns:
            content = re.sub(r"https?://" + re.escape(pat) + r"[^\s]*", "", content)

    content = SHORT_LINK_RE.sub("", content)
    content = PHONE_RE.sub("****_mask****", content)
    content = "\n".join(
        line for line in content.splitlines() if not NOISE_ONLY_LINE_RE.fullmatch(line)
    )
    return content.strip()


def split_paragraphs(text):
    """按空行切分文本,返回段落列表(去除空段落)"""
    text = QUOTE_SEPARATOR_RE.sub(r" \2", text)
    parts = PARAGRAPH_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p.strip()]
