"""Cursor file helpers for Feishu chat polling.

Cursor files use ``message_id|create_time``. Older files may contain only the
message id; callers should treat the returned create time as empty in that case.
"""


def parse_cursor_file(path):
    """Return ``(message_id, create_time)`` from a cursor file.

    Missing or blank files return ``(None, None)``. Legacy files containing only
    a message id return ``(message_id, "")``.
    """
    if not path.exists():
        return None, None
    content = path.read_text(encoding="utf-8").strip()
    if not content:
        return None, None
    if "|" in content:
        message_id, create_time = content.split("|", 1)
        return message_id, create_time
    return content, ""


def is_valid_create_time(create_time):
    """Return true for millisecond timestamp strings usable as a cursor anchor."""
    return bool(create_time and str(create_time).isdigit() and len(str(create_time)) >= 13)


def write_cursor_file(path, message_id, create_time):
    """Write a cursor file in canonical ``message_id|create_time`` format."""
    path.write_text(f"{message_id}|{create_time}", encoding="utf-8")


def write_valid_cursor_file(path, message_id, create_time):
    """Write the cursor only when both id and create time are valid."""
    if not message_id or not is_valid_create_time(create_time):
        return False
    write_cursor_file(path, message_id, create_time)
    return True


def resume_start_time(create_time):
    """Return the seconds timestamp to resume after a millisecond create time."""
    if not is_valid_create_time(create_time):
        return None
    return str(int(str(create_time)[:10]) + 2)


def should_advance_after_delivery(push_required, push_failed):
    """Allow polling to advance only after required webhook delivery succeeds."""
    return not push_required or not push_failed
