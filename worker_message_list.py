"""Helpers for Feishu message list request parameters."""

from worker_cursor import resume_start_time


def initial_message_start_time(last_ct, ts):
    """Return the first start_time value for message list pagination."""
    start_time_str = resume_start_time(last_ct)
    if start_time_str:
        return start_time_str
    if ts:
        return str(ts)
    return None


def build_message_list_params(chat_id, page, start_time_str, sort_type="ByCreateTimeAsc"):
    """Build messages list params while keeping start_time/page_token exclusive."""
    params = {
        "container_id_type": "chat",
        "container_id": chat_id,
        "page_size": 50,
        "sort_type": sort_type,
        "card_msg_content_type": "raw_card_content",
        "with_sender_name": "true",
    }
    next_start_time_str = start_time_str
    if page:
        params["page_token"] = page
    elif start_time_str:
        params["start_time"] = start_time_str
        next_start_time_str = None
    return params, next_start_time_str


def has_invalid_message_list_params(params):
    return "start_time" in params and "page_token" in params
