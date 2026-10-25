import json
import re


_EXTRACT_URL_RE = re.compile(r"https?://[^\s\)\]\"'>]+")
_TRAILING_URL_PUNCTUATION_RE = re.compile(r"[),.;:!?\u3002\uff0c\uff1b\uff1a\uff01\uff1f\u3001\uff09\u300b\u3011\u201d\u2019]+$")
_ATTACHMENT_META_SUFFIX_RE = re.compile(
    r"[,，](?:fileName|filename|name|objectName|downloadName|attname)\s*=.*$",
    re.IGNORECASE,
)


def extract_urls(text):
    if not text:
        return []
    return list(dict.fromkeys(normalize_extracted_url(url) for url in _EXTRACT_URL_RE.findall(text) if normalize_extracted_url(url)))


def normalize_extracted_url(url):
    if not url:
        return ""
    cleaned = str(url).strip()
    cleaned = _ATTACHMENT_META_SUFFIX_RE.sub("", cleaned)
    cleaned = cleaned.replace("&amp;", "&")
    cleaned = cleaned.rstrip(")]}\"'<>")
    cleaned = cleaned.replace("\u00a0", " ").strip()
    return _TRAILING_URL_PUNCTUATION_RE.sub("", cleaned)


def url_type(url):
    lower = (url or "").lower()
    if "share.note.youdao.com" in lower:
        return "youdao"
    if ".docx" in lower or lower.endswith(".docx"):
        return "docx"
    return "other"


def link_ingest_entry(url, source="raw"):
    return {
        "url": url,
        "urlType": url_type(url),
        "fetchStatus": "skipped",
        "source": source,
    }


def append_link(url, link_entries, seen_link_urls, source="raw"):
    if not url:
        return
    cleaned = normalize_extracted_url(url)
    if not cleaned.startswith(("http://", "https://")):
        return
    if cleaned in seen_link_urls:
        return
    seen_link_urls.add(cleaned)
    link_entries.append(link_ingest_entry(cleaned, source=source))


def is_filtered_link(url, url_pattern_res):
    if not url:
        return False
    return any(url_re.search(url) for url_re in (url_pattern_res or []))


def get_message_body_content(message):
    """Accept raw API messages (body.content) and CLI-normalized messages (content)."""
    if not isinstance(message, dict):
        return ""

    body = message.get("body")
    if isinstance(body, dict) and body.get("content") is not None:
        return body["content"]
    if isinstance(body, (str, list)):
        return body

    return message.get("content", "")


def _decode_json_value(value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _attachment_image_aliases(attachment):
    aliases = {}
    origins = []

    def visit(node):
        if isinstance(node, list):
            for item in node:
                visit(item)
            return
        if not isinstance(node, dict):
            return

        images = node.get("images")
        if isinstance(images, dict):
            entries = images.items()
        elif isinstance(images, list):
            entries = enumerate(images)
        else:
            entries = ()

        for alias, image in entries:
            if not isinstance(image, dict):
                continue
            origin = image.get("origin_key") or image.get("image_key") or image.get("image_token")
            if not origin:
                continue
            origin = str(origin)
            origins.append(origin)
            aliases[str(alias)] = origin
            for key in ("id", "key", "image_key", "image_token", "origin_key"):
                value = image.get(key)
                if value:
                    aliases[str(value)] = origin

        for value in node.values():
            if isinstance(value, (dict, list)):
                visit(value)

    visit(_decode_json_value(attachment))
    return aliases, list(dict.fromkeys(origins))


def _append_image_key(node, image_keys, seen_image_keys, image_aliases=None):
    attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
    image_key = (
        node.get("image_key")
        or node.get("img_key")
        or node.get("origin_key")
        or attrs.get("image_key")
        or attrs.get("img_key")
    )
    if image_key and image_aliases:
        image_key = image_aliases.get(str(image_key), image_key)
    if image_key and image_key not in seen_image_keys:
        seen_image_keys.add(image_key)
        image_keys.append(image_key)


def _append_card_text(value, text_parts):
    if isinstance(value, str) and value:
        text_parts.append(value)
    elif isinstance(value, dict):
        for key in ("text", "content", "plain_text", "value"):
            nested = value.get(key)
            if isinstance(nested, str) and nested:
                text_parts.append(nested)
                return


def _extract_rich_parts(
    node,
    text_parts,
    image_keys,
    seen_image_keys,
    link_entries=None,
    seen_link_urls=None,
    image_aliases=None,
    skip_root_header=False,
):
    if isinstance(node, list):
        for item in node:
            _extract_rich_parts(
                item, text_parts, image_keys, seen_image_keys, link_entries, seen_link_urls, image_aliases
            )
        return

    if not isinstance(node, dict):
        return

    # A card header is metadata; nested component headers can contain real content.
    if skip_root_header and node.get("tag") == "header":
        return

    tag = node.get("tag")
    if tag in ("text", "markdown", "plain_text"):
        card_property = node.get("property") if isinstance(node.get("property"), dict) else {}
        _append_card_text(
            node.get("text")
            or node.get("content")
            or node.get("plain_text")
            or card_property.get("content"),
            text_parts,
        )
    elif tag == "img":
        _append_image_key(node, image_keys, seen_image_keys, image_aliases)
    elif tag == "a":
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        href = attrs.get("href") or attrs.get("url") or node.get("href") or node.get("url") or ""
        label = node.get("text", "")
        if link_entries is not None and seen_link_urls is not None:
            append_link(href, link_entries, seen_link_urls, source="rich_a")
        text_parts.append(f"{label} {href}".strip() if href else label)
    elif tag == "hr":
        text_parts.append("-----")
    elif node.get("image_key") or node.get("img_key") or node.get("origin_key"):
        _append_image_key(node, image_keys, seen_image_keys, image_aliases)

    for key, value in node.items():
        if skip_root_header and key == "header":
            continue
        if isinstance(value, (dict, list)):
            _extract_rich_parts(
                value, text_parts, image_keys, seen_image_keys, link_entries, seen_link_urls, image_aliases
            )


def extract_text_and_images(body_content):
    if not body_content:
        return [], [], []
    try:
        obj = body_content if isinstance(body_content, (dict, list)) else json.loads(body_content)
    except Exception:
        links = []
        seen_link_urls = set()
        for url in extract_urls(body_content):
            append_link(url, links, seen_link_urls, source="raw_text")
        return [body_content], [], links

    if isinstance(obj, str):
        links = []
        seen_link_urls = set()
        for url in extract_urls(obj):
            append_link(url, links, seen_link_urls, source="raw_text")
        return [obj], [], links

    candidates = []
    image_aliases = {}
    attachment_image_keys = []
    if isinstance(obj, dict):
        if obj.get("json_card") is not None:
            candidates.append((_decode_json_value(obj.get("json_card")), True))
            image_aliases, attachment_image_keys = _attachment_image_aliases(obj.get("json_attachment"))
        for key in ("content_v2", "content", "elements"):
            if obj.get(key) is not None:
                candidates.append((_decode_json_value(obj[key]), False))
        if not candidates:
            candidates.append((obj, False))
    else:
        candidates.append((obj, False))

    for root, has_card_attachments in candidates:
        text_parts = []
        image_keys = []
        links = []
        seen_image_keys = set()
        seen_link_urls = set()
        _extract_rich_parts(
            root,
            text_parts,
            image_keys,
            seen_image_keys,
            links,
            seen_link_urls,
            image_aliases,
            skip_root_header=True,
        )
        if has_card_attachments:
            for image_key in attachment_image_keys:
                if image_key not in seen_image_keys:
                    seen_image_keys.add(image_key)
                    image_keys.append(image_key)
        for part in text_parts:
            for url in extract_urls(part):
                append_link(url, links, seen_link_urls, source="raw_text")
        if text_parts or image_keys or links:
            return text_parts, image_keys, links

    if isinstance(obj, dict) and isinstance(obj.get("text"), str) and obj["text"]:
        links = []
        seen_link_urls = set()
        for url in extract_urls(obj["text"]):
            append_link(url, links, seen_link_urls, source="raw_text")
        return [obj["text"]], [], links
    return [], [], []


def extract_text(body_content):
    parts, _, _ = extract_text_and_images(body_content)
    return "\n".join(parts)
