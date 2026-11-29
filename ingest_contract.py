"""Shared payload contract for msgFlowWeb /api/ingest."""

INGEST_CONTRACT_VERSION = 1
VALID_OCR_STATUSES = {
    "success",
    "failed",
    "pending",
    "resource_deleted",
    "resource_permission_failed",
}


def _clean_string(value):
    return str(value or "").strip()


def _normalize_image_entry(entry):
    if isinstance(entry, str):
        image_key = _clean_string(entry)
        return {"imageKey": image_key, "ocrText": "", "ocrStatus": "pending"} if image_key else None
    if not isinstance(entry, dict):
        return None
    image_key = _clean_string(entry.get("imageKey"))
    if not image_key:
        return None
    status = _clean_string(entry.get("ocrStatus"))
    if status not in VALID_OCR_STATUSES:
        status = "pending"
    return {
        "imageKey": image_key,
        "ocrText": str(entry.get("ocrText") or ""),
        "ocrStatus": status,
    }


def _normalize_link_entry(entry):
    if isinstance(entry, str):
        url = _clean_string(entry)
        return {"url": url, "urlType": "other", "fetchStatus": "skipped"} if url else None
    if not isinstance(entry, dict):
        return None
    url = _clean_string(entry.get("url"))
    if not url:
        return None
    return {
        "url": url,
        "urlType": _clean_string(entry.get("urlType")) or "other",
        "extractedText": entry.get("extractedText") if isinstance(entry.get("extractedText"), str) else None,
        "fetchStatus": _clean_string(entry.get("fetchStatus")) or "skipped",
        "errorMessage": entry.get("errorMessage") if isinstance(entry.get("errorMessage"), str) else None,
    }


def build_ingest_message(
    feishu_msg_id,
    content,
    created_at,
    images=None,
    links=None,
    ingested_at=None,
):
    """Build one message according to ingest contract v1.

    Web still accepts the legacy string-encoded images/links fields, but the
    canonical producer payload is structured JSON arrays.
    """
    message = {
        "feishuMsgId": _clean_string(feishu_msg_id),
        "content": str(content or ""),
        "createdAt": _clean_string(created_at),
    }
    ingested_at = _clean_string(ingested_at)
    if ingested_at:
        message["ingestedAt"] = ingested_at
    if images is not None:
        image_entries = [_normalize_image_entry(item) for item in images]
        message["images"] = [item for item in image_entries if item]
    if links is not None:
        link_entries = [_normalize_link_entry(item) for item in links]
        message["links"] = [item for item in link_entries if item]
    return message


def build_ingest_request(channel_uuid, messages):
    return {
        "channelId": _clean_string(channel_uuid),
        "messages": list(messages or []),
    }
