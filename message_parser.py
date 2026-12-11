import datetime
import json
import re


_EXTRACT_URL_RE = re.compile(r"https?://[^\s\)\]\"'>]+")
_TRAILING_URL_PUNCTUATION_RE = re.compile(r"[),.;:!?\u3002\uff0c\uff1b\uff1a\uff01\uff1f\u3001\uff09\u300b\u3011\u201d\u2019]+$")
_ATTACHMENT_META_SUFFIX_RE = re.compile(
    r"[,，](?:fileName|filename|name|objectName|downloadName|attname)\s*=.*$",
    re.IGNORECASE,
)
_CARD_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
_CARD_SPEAKER_TIME_RE = re.compile(
    r"^\s*(?P<speaker>\S.*?)\s+"
    r"(?P<stamp>(?:\d{4}-)?\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}:\d{2})"
    r"(?P<tail>\s*\S.*)$"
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


def _card_body_elements(card):
    if not isinstance(card, dict):
        return []
    body = card.get("body")
    if not isinstance(body, dict):
        return []
    body_property = body.get("property")
    if isinstance(body_property, dict) and isinstance(body_property.get("elements"), list):
        return body_property["elements"]
    elements = body.get("elements")
    return elements if isinstance(elements, list) else []


def _iter_card_text(node):
    if isinstance(node, list):
        for item in node:
            yield from _iter_card_text(item)
        return
    if not isinstance(node, dict) or node.get("tag") == "header":
        return

    tag = node.get("tag")
    card_property = node.get("property") if isinstance(node.get("property"), dict) else {}
    value = (
        node.get("text")
        or node.get("content")
        or node.get("plain_text")
        or card_property.get("content")
    )
    if tag in ("text", "markdown", "plain_text") and isinstance(value, str):
        yield value
        return

    for key, child in node.items():
        if key != "header" and isinstance(child, (dict, list)):
            yield from _iter_card_text(child)


def _card_time_element(card):
    elements = _card_body_elements(card)
    if not elements:
        return None, None
    first = elements[0]
    value = "".join(_iter_card_text(first)).strip()
    if not _CARD_TIME_RE.fullmatch(value):
        return None, None
    try:
        datetime.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None, None
    return value, first


def extract_card_message_time(body_content):
    """Return a valid timestamp from the first body element of a Feishu card."""
    obj = _decode_json_value(body_content)
    if not isinstance(obj, dict):
        return None
    card = _decode_json_value(obj.get("json_card")) if obj.get("json_card") is not None else obj
    value, _ = _card_time_element(card)
    return value

RICH_CONTAINER_TAGS = ("markdown", "heading", "text", "plain_text")
STRUCTURAL_TAGS = (
    "body", "property", "collapsible_panel", "blockquote", "column",
    "column_set", "table", "row", "cell", "div",
)


def _card_node_children(node):
    """Return a card element's child element list, if it has one."""
    if not isinstance(node, dict):
        return None
    prop = node.get("property") if isinstance(node.get("property"), dict) else {}
    for holder in (prop, node):
        elements = holder.get("elements")
        if isinstance(elements, list):
            return elements
    return None


def _card_node_text(node):
    if not isinstance(node, dict):
        return ""
    prop = node.get("property") if isinstance(node.get("property"), dict) else {}
    value = (
        node.get("text")
        or node.get("content")
        or node.get("plain_text")
        or prop.get("content")
        or prop.get("text")
    )
    return value if isinstance(value, str) else ""


def _card_link_href(node):
    prop = node.get("property") if isinstance(node.get("property"), dict) else {}
    raw = (
        node.get("href")
        or node.get("url")
        or node.get("link")
        or prop.get("href")
        or prop.get("url")
        or prop.get("link")
    )
    if isinstance(raw, dict):
        raw = raw.get("url") or raw.get("href")
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _link_display(node, href):
    """Render a link node as readable text: a URL once, or 'label url' for files."""
    label = _card_node_text(node)
    label = re.sub(r",fileSize=\d+", "", label).strip()
    if not href:
        return label
    if not label or label == href or label.startswith(("http://", "https://")):
        return href
    return f"{label} {href}"


def _render_children(children, mode, ctx):
    """Render sibling card elements into a list of text lines.

    mode == "inline": children are runs of one rich-text line; only ``br`` and
    block-level elements (e.g. a ``heading``) start a new line, plain text and
    link runs are glued. mode == "block": each child element is its own block.
    """
    lines = []
    buffer = []

    def flush(blank=False):
        if buffer:
            lines.append("".join(buffer))
            buffer.clear()
        elif blank:
            lines.append("")

    for child in children:
        if isinstance(child, list):
            flush()
            lines.extend(_render_children(child, mode, ctx))
            continue
        if not isinstance(child, dict):
            continue
        if child is ctx["skip_node"]:
            continue
        tag = child.get("tag")
        if tag == "header":
            continue
        if tag == "br":
            flush(blank=True)
            continue
        if tag == "img" or child.get("image_key") or child.get("img_key") or child.get("origin_key"):
            flush()
            _append_image_key(child, ctx["image_keys"], ctx["seen_image_keys"], ctx["image_aliases"])
            continue
        if tag in ("a", "link"):
            href = _card_link_href(child)
            if href and ctx["link_entries"] is not None:
                append_link(href, ctx["link_entries"], ctx["seen_link_urls"], source=f"rich_{tag}")
            buffer.append(_link_display(child, href))
            continue
        if tag == "hr":
            flush()
            lines.append("-----")
            continue

        kids = _card_node_children(child)
        if kids is not None:
            # A container element.
            if tag in RICH_CONTAINER_TAGS:
                if tag == "heading":
                    # A heading always occupies its own block; its children are
                    # inline runs of that single line. Some Feishu cards glue a
                    # speaker timestamp to the speaker's first sentence inside
                    # that heading, so restore the semantic block boundary.
                    flush()
                    heading_lines = _render_children(kids, "inline", ctx)
                    lines.extend(_split_card_speaker_lines(heading_lines))
                elif mode == "inline":
                    # Nested rich container within an inline run: merge inline.
                    buffer.extend(_render_children(kids, "inline", ctx))
                else:
                    flush()
                    lines.extend(_render_children(kids, "inline", ctx))
            else:
                # Structural wrapper (body / property / collapsible_panel / ...).
                flush()
                lines.extend(_render_children(kids, "block", ctx))
            continue

        text = _card_node_text(child)
        if text:
            if mode == "inline":
                buffer.append(text)
            else:
                flush()
                lines.append(text)
    flush()
    return lines


def _trim_blank_lines(lines):
    start = 0
    end = len(lines)
    while start < end and lines[start].strip() == "":
        start += 1
    while end > start and lines[end - 1].strip() == "":
        end -= 1
    return lines[start:end]


def _split_card_speaker_lines(lines):
    """Keep a card speaker's identity/timestamp separate from the message body."""
    split_lines = []
    for line in lines:
        match = _CARD_SPEAKER_TIME_RE.fullmatch(line)
        header = line[: match.end("stamp")].rstrip() if match else ""
        body = line[match.start("tail"):].lstrip() if match else ""
        if match and body:
            split_lines.extend([header, body])
        else:
            split_lines.append(line)
    return split_lines


def _lines_to_parts(lines):
    parts = []
    for index, line in enumerate(lines):
        if index:
            parts.append("\n")
        parts.append(line)
    return parts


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
        image_keys = []
        seen_image_keys = set()
        links = []
        seen_link_urls = set()
        _, skip_node = _card_time_element(root)
        ctx = {
            "image_keys": image_keys,
            "seen_image_keys": seen_image_keys,
            "link_entries": links,
            "seen_link_urls": seen_link_urls,
            "image_aliases": image_aliases,
            "skip_node": skip_node,
        }
        lines = _trim_blank_lines(_render_lines(root, ctx))
        if has_card_attachments:
            for image_key in attachment_image_keys:
                if image_key not in seen_image_keys:
                    seen_image_keys.add(image_key)
                    image_keys.append(image_key)
        text_parts = _lines_to_parts(lines)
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


def _render_lines(root, ctx):
    if isinstance(root, list):
        return _render_children(root, "block", ctx)
    if not isinstance(root, dict):
        return []
    kids = _card_node_children(root)
    if kids is not None:
        mode = "inline" if root.get("tag") in RICH_CONTAINER_TAGS else "block"
        return _render_children(kids, mode, ctx)
    for key in ("body", "content", "content_v2", "property"):
        value = root.get(key)
        if isinstance(value, (dict, list)):
            sub = _render_lines(value, ctx)
            if sub:
                return sub
    for value in root.values():
        if isinstance(value, (dict, list)):
            sub = _render_lines(value, ctx)
            if sub:
                return sub
    text = _card_node_text(root)
    return [text] if text else []


def extract_text(body_content):
    parts, _, _ = extract_text_and_images(body_content)
    return "".join(parts)
