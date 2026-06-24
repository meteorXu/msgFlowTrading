"""Chat task configuration normalization helpers."""


def normalize_worker_chat_ids(raw_chat_ids):
    """Normalize worker task chat_ids while preserving legacy worker behavior.

    The worker historically accepted only list[str | dict]. Strings become
    ``{"chat_id": value}``; dict entries are passed through unchanged; other
    values are ignored.
    """
    if not raw_chat_ids:
        return []

    result = []
    for item in raw_chat_ids:
        if isinstance(item, str):
            result.append({"chat_id": item})
        elif isinstance(item, dict):
            result.append(item)
    return result
