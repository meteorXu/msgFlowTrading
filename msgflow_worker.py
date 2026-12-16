#!/usr/bin/env python3
"""
msgflow_worker.py - 用 PowerShell 管道传参给 lark-cli,解析 Feishu post 富文本
"""
import json
import os
import sys
import time
import re
import requests
import traceback
from pathlib import Path

from lark_client import (
    build_env,
    check_auth_error,
    is_rate_limit_error,
    is_transient_lark_network_error,
    rate_limit_cooldown_seconds,
    run_lark,
)
from content_filter import clean_text, contains_any_keyword, split_paragraphs
from ingest_client import flush_ingest_queue, ingest_to_msgflowweb
from lease_lock import chat_file_lock
from link_fetcher import fetch_link_content as _fetch_link_content
from lark_rate_limit import get_limiter
from message_parser import (
    extract_card_message_time,
    extract_text_and_images,
    get_message_body_content,
)
from notifier import send_notify as _send_notify
from ocr_image_pipeline import (
    build_ocr_failure_results,
    download_images_batch,
    has_ocr_text,
)
from ocr_retry_pipeline import process_ocr_retry_results
from state_store import (
    STATE_DIR,
    load_ingest_outbox,
    load_ocr_failed_outbox,
    load_ocr_retry_outbox,
    save_ingest_outbox,
    save_ocr_failed_outbox,
    save_ocr_retry_outbox,
    update_message_state,
)
from webhook_sender import (
    send_card_with_context as _send_card,
    webhook_allowed as _webhook_allowed,
)
from worker_message_pipeline import (
    build_baidu_pan_notify_text,
    build_failed_ocr_retry_entries,
    build_final_message_text,
    build_message_ingest_payload,
    contains_baidu_pan_content,
    contains_vip_publish_group_content,
    collect_ingest_links,
    current_utc_iso,
    has_structured_message_payload,
    is_feishu_placeholder,
    message_matches_filter_content,
    message_created_at_iso,
    message_has_time_head,
    normalize_image_placeholder_text,
    strip_inline_image_placeholders,
    should_discard_empty_clean_message,
    should_skip_empty_raw_message,
    text_self_sufficient,
)
from worker_chat_config import (
    normalize_ingest_batch_size,
    normalize_worker_chat_ids,
    parse_init_time_timestamp,
)
from worker_message_list import (
    build_message_list_params,
    has_invalid_message_list_params,
    initial_message_start_time,
)
from worker_cursor import (
    parse_cursor_file,
    should_advance_after_delivery,
    write_cursor_file,
    write_valid_cursor_file,
)
from worker_ocr_backfill import (
    build_failed_status_ingest_messages,
    coerce_ingest_images,
    format_ocr_backfill_time,
    log_msg_id,
)
from worker_ocr_outbox import (
    enqueue_ocr_retry_entries,
    merge_ocr_retry_entries,
    ocr_retry_entry_key,
    filter_terminal_ocr_entries,
    save_ocr_retry_outbox_preserving_new,
)

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"

USER_NOTIFY_ID = None  # 启动时从配置文件加载

STATE_DIR.mkdir(exist_ok=True)
INLINE_OCR_RETRY_ENABLED = os.environ.get("MSGFLOW_INLINE_OCR_RETRY_ENABLED", "0") == "1"

_HTTP = requests.Session()

# The web app is the only one that knows which images are gone at the source.
# The base url and the token come from the collector configuration.
_MSGFLOW_API_BASE = ""
_MSGFLOW_INGEST_TOKEN = ""


def _set_msgflow_api(cfg):
    global _MSGFLOW_API_BASE, _MSGFLOW_INGEST_TOKEN
    url = str((cfg or {}).get("msgflowweb_ingest_url") or "")
    _MSGFLOW_API_BASE = url.split("/api/", 1)[0].rstrip("/")
    _MSGFLOW_INGEST_TOKEN = str((cfg or {}).get("msgflowweb_ingest_token") or "").strip()
_HTTP.mount("http://", requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50))
_HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50))
def _chat_file_lock(chat_id):
    return chat_file_lock(STATE_DIR, chat_id)


_TEXT_SUFFICIENT_PATTERNS = (
    r"https?://",
    r"网盘",
    r"提取码",
    r"密码\s*[:：]",
    r"二维码",
)


def _text_self_sufficient(content):
    """Backward-compatible local alias for the OCR retry skip heuristic."""
    return text_self_sufficient(content)


def _enqueue_ocr_retry_entries(channel_uuid, entries):
    result = enqueue_ocr_retry_entries(
        channel_uuid,
        entries,
        load_ocr_retry_outbox,
        save_ocr_retry_outbox,
    )
    if result["added"]:
        print(f"[OCR][retry] queued {result['added']} image(s), pending={result['pending']}")


def _ocr_retry_entry_key(entry):
    return ocr_retry_entry_key(entry)


def _merge_ocr_retry_entries(*groups):
    return merge_ocr_retry_entries(*groups)


def _save_ocr_retry_outbox_preserving_new(channel_uuid, original_queue, desired_entries):
    """Save processed retry state without dropping entries queued meanwhile.

    A fetch cycle can enqueue new image OCR entries while a retry batch is still
    processing an older outbox snapshot. Re-saving that stale snapshot would
    erase the newly queued entries, leaving DB rows stuck at pending.
    """
    result = save_ocr_retry_outbox_preserving_new(
        channel_uuid,
        original_queue,
        desired_entries,
        load_ocr_retry_outbox,
        save_ocr_retry_outbox,
    )
    if result["preserved"]:
        print(f"[OCR][retry] preserved {result['preserved']} concurrently queued image(s)")


def _enqueue_ocr_failed_entries(channel_uuid, entries):
    result = enqueue_ocr_retry_entries(
        channel_uuid,
        entries,
        load_ocr_failed_outbox,
        save_ocr_failed_outbox,
    )
    if result["added"]:
        print(f"[OCR][failed] queued {result['added']} image(s), pending={result['pending']}")


def _save_ocr_failed_outbox_preserving_new(channel_uuid, original_queue, desired_entries):
    result = save_ocr_retry_outbox_preserving_new(
        channel_uuid,
        original_queue,
        desired_entries,
        load_ocr_failed_outbox,
        save_ocr_failed_outbox,
    )
    if result["preserved"]:
        print(f"[OCR][failed] preserved {result['preserved']} concurrently queued image(s)")


def _format_ocr_backfill_time(created_at):
    return format_ocr_backfill_time(created_at)


def _coerce_ingest_images(value):
    return coerce_ingest_images(value)


def _log_msg_id(value):
    return log_msg_id(value)


def _channel_task_keywords(config, channel_uuid):
    if not isinstance(config, dict):
        return []
    tasks = config.get("tasks")
    if not isinstance(tasks, list):
        return []
    for task in tasks:
        if isinstance(task, dict) and task.get("channelUuid") == channel_uuid:
            keywords = task.get("keywords")
            if isinstance(keywords, str):
                return [keywords] if keywords else []
            if isinstance(keywords, list):
                return [keyword for keyword in keywords if isinstance(keyword, str) and keyword]
            return []
    return []


def _process_ocr_retry_outbox(channel_uuid, cfg, filters, task_tid, webhooks=None, group_name=None, limit=10, chat_id=None, notify_ids=None):
    if not INLINE_OCR_RETRY_ENABLED:
        return
    queue = load_ocr_retry_outbox(channel_uuid)
    if not queue:
        return
    batch = queue[:limit]
    rest = queue[limit:]
    download_items = [
        (entry.get("imageKey"), entry.get("feishuMsgId") or entry.get("messageId"))
        for entry in batch
        if entry.get("imageKey") and (entry.get("feishuMsgId") or entry.get("messageId"))
    ]
    if not download_items:
        _save_ocr_retry_outbox_preserving_new(channel_uuid, queue, rest)
        return

    # ????????: ?? attempts ??? Paddle/SiliconFlow ???
    ctx_by_key = {
        entry.get("imageKey"): {
            "channel_name": group_name,
            "channel_uuid": channel_uuid,
            "chat_id": chat_id,
            "message_id": entry.get("feishuMsgId") or entry.get("messageId"),
            "attempts": int(entry.get("attempts") or 0),
        }
        for entry in batch if entry.get("imageKey")
    }

    print(f"[OCR][retry] processing {len(download_items)} image(s), backlog={len(queue)}")
    download_errors = {}
    key_to_b64 = download_images_batch(
        BASE_DIR, download_items, contexts=ctx_by_key, errors_out=download_errors
    )
    import ocr_engine as _ocr_eng
    _NO_TEXT = getattr(_ocr_eng, "NO_TEXT", None)
    _RETRY_LATER = getattr(_ocr_eng, "_OCR_RETRY_LATER", None)
    try:
        retry_results = ocr_images_batch(key_to_b64, filters, task_tid=task_tid, ctx_by_key=ctx_by_key)
        retry_results.update({
            key: reason for key, reason in download_errors.items()
            if reason in {"resource_deleted", "resource_permission_failed"}
        })
    except Exception as e:
        print(f"[OCR][retry] batch failed: {e}")
        terminal_downloads = {
            key: reason for key, reason in download_errors.items()
            if reason in {"resource_deleted", "resource_permission_failed"}
        }
        if not terminal_downloads:
            _save_ocr_retry_outbox_preserving_new(channel_uuid, queue, queue)
            return
        retry_results = build_ocr_failure_results(ctx_by_key, download_errors, _RETRY_LATER)

    # ?? OCR ?????????????? task ??????
    # 把整个 queue 原样回写，attempts 不增，让其他 task 优先抢锁。
    terminal_download_results = {"resource_deleted", "resource_permission_failed"}
    if retry_results and not any(
        has_ocr_text(text) or text in terminal_download_results
        for text in retry_results.values()
    ):
        print(
            f"[OCR][retry] batch all failed "
            f"({len(retry_results)}/{len(download_items)} attempted), "
            f"rotating batch to queue tail; queue will retry next cycle"
        )
        _save_ocr_retry_outbox_preserving_new(channel_uuid, queue, rest + batch)
        return

    pan_notify_only_entries = []
    retry_batch = []
    retry_results_for_ingest = {}
    for entry in batch:
        image_key = entry.get("imageKey")
        raw = retry_results.get(image_key)
        # NOTE: 百度网盘链接过滤已禁用，现在允许这些链接进入 ingestdb
        # if has_ocr_text(raw) and contains_baidu_pan_content(raw):
        #     pan_notify_only_entries.append((entry, raw))
        #     continue
        retry_batch.append(entry)
        if image_key:
            retry_results_for_ingest[image_key] = raw

    # NOTE: 百度网盘通知逻辑已禁用
    # for entry, raw in pan_notify_only_entries:
    #     update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty")
    #     print(
    #         f"[OCR][retry] DROP pan_notify_only channel={group_name} "
    #         f"msg={_log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')}"
    #     )
    #     send_notify(
    #         build_baidu_pan_notify_text(
    #             group_name or channel_uuid or "OCR retry",
    #             entry.get("feishuMsgId"),
    #             content=entry.get("content"),
    #             image_key=entry.get("imageKey"),
    #             ocr_text=raw,
    #         ),
    #         notify_ids=notify_ids,
    #     )

    entry_by_key = {entry.get("imageKey"): entry for entry in retry_batch if entry.get("imageKey")}
    retry_decision = process_ocr_retry_results(
        retry_batch,
        retry_results_for_ingest,
        filters,
        no_text_marker=_NO_TEXT,
        retry_later_markers=[_RETRY_LATER] if _RETRY_LATER else None,
        blocked_keywords=_channel_task_keywords(cfg, channel_uuid),
    )
    terminal_entries = (
        retry_decision.get("resource_deleted_entries", [])
        + retry_decision.get("resource_permission_failed_entries", [])
    )
    for entry in terminal_entries:
        reason = entry.get("terminalReason") or "download_failed"
        update_message_state(
            channel_uuid,
            entry.get("feishuMsgId"),
            ocrStatus=f"ocr_{reason}",
            ocrTerminalReason=reason,
            ocrAttempts=entry.get("attempts"),
        )
        print(
            f"[OCR][retry][terminal] reason={reason} "
            f"msg={_log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')}"
        )
    terminal_messages = build_failed_status_ingest_messages(terminal_entries)
    if terminal_messages and not ingest_to_msgflowweb(_HTTP, channel_uuid, terminal_messages, cfg):
        print(f"[OCR][retry][terminal] status sync failed channel={channel_uuid}")
    for entry in retry_decision["no_text_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty")
        print(f"[OCR][retry] DROP no_text channel={group_name} channel_uuid={channel_uuid} "
              f"msg={_log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')} "
              f"attempts={entry.get('attempts')}")
    failed_ocr_entries = retry_decision["still_pending"]
    for entry in failed_ocr_entries:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_failed", ocrAttempts=entry["attempts"])
    for entry in retry_decision["filtered_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty")
        print(f"[OCR][retry] DROP filtered_empty channel={group_name} "
              f"msg={_log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')} "
              f"(OCR raw cleaned to noise only)")
    for entry in retry_decision["keyword_filtered_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty")
        print(f"[OCR][retry] DROP channel-keyword match channel={group_name} "
              f"msg={_log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')}")
    no_text_count = len(retry_decision["no_text_entries"])
    filtered_count = len(retry_decision["filtered_entries"])
    pan_count = len(pan_notify_only_entries)
    keyword_filtered_count = len(retry_decision["keyword_filtered_entries"])
    if no_text_count or filtered_count or keyword_filtered_count or pan_count:
        print(f"[OCR][retry] dropped no_text={no_text_count} filtered_empty={filtered_count} "
              f"channel_keyword={keyword_filtered_count} pan_notify_only={pan_count} from queue")

    ingest_messages = retry_decision["successful_messages"]
    successful_ocr_texts = retry_decision["successful_ocr_texts"]
    main_requeue = []

    if ingest_messages:
        ok = ingest_to_msgflowweb(_HTTP, channel_uuid, ingest_messages, cfg)
        if ok:
            print(f"[OCR][retry] updated {len(ingest_messages)} message(s) in msgflowweb")
            for msg in ingest_messages:
                update_message_state(channel_uuid, msg.get("feishuMsgId"), ocrStatus="ocr_success")
            if webhooks and _webhook_allowed(group_name):
                for msg in ingest_messages:
                    msg_id = msg.get("feishuMsgId")
                    texts = [
                        text.strip()
                        for text in successful_ocr_texts.get(msg_id, [])
                        if text and text.strip()
                    ]
                    if not texts:
                        continue
                    time_str = _format_ocr_backfill_time(msg.get("createdAt"))
                    supplement = "[补]\n" + "\n\n".join(texts)
                    sent = _send_card(
                        supplement,
                        time_str,
                        webhooks,
                        task_tid,
                        group_name or "OCR补发",
                        header_label=group_name,
                    )
                    update_message_state(
                        channel_uuid,
                        msg_id,
                        ocrWebhookBackfillPushed=bool(sent),
                    )
                    if sent:
                        print(f"[OCR][retry] webhook backfill pushed msg={_log_msg_id(msg_id)}")
                    else:
                        print(f"[OCR][retry] webhook backfill failed msg={_log_msg_id(msg_id)}")
        else:
            for msg in ingest_messages:
                images = _coerce_ingest_images(msg.get("images"))
                for image in images:
                    original = entry_by_key.get(image.get("imageKey"))
                    if original:
                        main_requeue.append(original)

    if failed_ocr_entries:
        _enqueue_ocr_failed_entries(channel_uuid, failed_ocr_entries)

    _save_ocr_retry_outbox_preserving_new(channel_uuid, queue, rest + main_requeue)


def send_notify(text, notify_ids=None):
    _send_notify(BASE_DIR, text, notify_ids=notify_ids)



def fetch_link_content(url):
    return _fetch_link_content(_HTTP, BASE_DIR, url)


# ============================================================
# OCR 引擎(调用 ocr_engine.py 批量接口)
# ============================================================
def ocr_images_batch(image_key_to_b64, filters, task_tid=None, ctx_by_key=None):
    """
    对已下载好的图片批量 OCR,严格保序。
    image_key_to_b64: dict {image_key: b64_string}
    task_tid: 若传入则同时写 logs/llm_task_N_YYYY-MM-DD.log
    ctx_by_key: 可选 dict {image_key: ctx} — 透传 channel/chat/attempts 给引擎路由+日志。
    返回: dict {image_key: ocr_text_or_None}
    """
    if not image_key_to_b64:
        return {}
    keys = list(image_key_to_b64.keys())
    items = [(image_key_to_b64[ik], ik) for ik in keys]
    contexts = None
    if ctx_by_key:
        contexts = [dict(ctx_by_key.get(ik) or {}, image_key=ik) for ik in keys]
    from importlib import import_module
    ocr_mod = import_module("ocr_engine")
    ocr_results = ocr_mod.ocr_batch(items, task_tid=task_tid, contexts=contexts)
    return {ik: text for ik, text in zip(keys, ocr_results)}


def _ocr_minimax_only_images_batch(image_key_to_b64, task_tid=None, ctx_by_key=None):
    if not image_key_to_b64:
        return {}
    keys = list(image_key_to_b64.keys())
    items = [(image_key_to_b64[ik], ik) for ik in keys]
    contexts = None
    if ctx_by_key:
        contexts = [dict(ctx_by_key.get(ik) or {}, image_key=ik) for ik in keys]
    from importlib import import_module

    ocr_mod = import_module("ocr_engine")
    ocr_results = ocr_mod.ocr_minimax_only_batch(items, task_tid=task_tid, contexts=contexts)
    return {ik: text for ik, text in zip(keys, ocr_results)}


def _process_ocr_failed_outbox(channel_uuid, cfg, filters, task_tid, webhooks=None, group_name=None, limit=10, chat_id=None):
    if not INLINE_OCR_RETRY_ENABLED:
        return

    import ocr_engine as _ocr_eng

    if not getattr(_ocr_eng, "_has_minimax_key_source", lambda: False)():
        return

    queue = load_ocr_failed_outbox(channel_uuid)
    if not queue:
        return
    batch = queue[:limit]
    rest = queue[limit:]
    download_items = [
        (entry.get("imageKey"), entry.get("feishuMsgId") or entry.get("messageId"))
        for entry in batch
        if entry.get("imageKey") and (entry.get("feishuMsgId") or entry.get("messageId"))
    ]
    if not download_items:
        _save_ocr_failed_outbox_preserving_new(channel_uuid, queue, rest)
        return

    ctx_by_key = {
        entry.get("imageKey"): {
            "channel_name": group_name,
            "channel_uuid": channel_uuid,
            "chat_id": chat_id,
            "message_id": entry.get("feishuMsgId") or entry.get("messageId"),
            "attempts": int(entry.get("attempts") or 0),
        }
        for entry in batch if entry.get("imageKey")
    }

    print(f"[OCR][failed] processing {len(download_items)} image(s), backlog={len(queue)}")
    download_errors = {}
    key_to_b64 = download_images_batch(
        BASE_DIR, download_items, contexts=ctx_by_key, errors_out=download_errors
    )
    _RETRY_LATER = getattr(_ocr_eng, "_OCR_RETRY_LATER", None)
    try:
        retry_results = _ocr_minimax_only_images_batch(key_to_b64, task_tid=task_tid, ctx_by_key=ctx_by_key)
        retry_results.update({
            key: reason for key, reason in download_errors.items()
            if reason in {"resource_deleted", "resource_permission_failed"}
        })
    except Exception as e:
        print(f"[OCR][failed] batch failed: {e}")
        terminal_downloads = {
            key: reason for key, reason in download_errors.items()
            if reason in {"resource_deleted", "resource_permission_failed"}
        }
        if not terminal_downloads:
            _save_ocr_failed_outbox_preserving_new(channel_uuid, queue, queue)
            return
        retry_results = build_ocr_failure_results(ctx_by_key, download_errors, _RETRY_LATER)

    no_text_marker = getattr(_ocr_eng, "NO_TEXT", None)
    retry_decision = process_ocr_retry_results(
        batch,
        retry_results,
        filters,
        no_text_marker=no_text_marker,
        retry_later_markers=[_RETRY_LATER] if _RETRY_LATER else None,
        blocked_keywords=_channel_task_keywords(cfg, channel_uuid),
    )
    terminal_entries = (
        retry_decision.get("resource_deleted_entries", [])
        + retry_decision.get("resource_permission_failed_entries", [])
    )
    for entry in terminal_entries:
        reason = entry.get("terminalReason") or "download_failed"
        update_message_state(
            channel_uuid,
            entry.get("feishuMsgId"),
            ocrStatus=f"ocr_{reason}",
            ocrTerminalReason=reason,
            ocrAttempts=entry.get("attempts"),
        )
        print(
            f"[OCR][failed][terminal] reason={reason} "
            f"msg={_log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')}"
        )
    terminal_messages = build_failed_status_ingest_messages(terminal_entries)
    if terminal_messages and not ingest_to_msgflowweb(_HTTP, channel_uuid, terminal_messages, cfg):
        print(f"[OCR][failed][terminal] status sync failed channel={channel_uuid}")

    for entry in retry_decision["no_text_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty", ocrFinalDiscarded=True)
    for entry in retry_decision["filtered_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty", ocrFinalDiscarded=True)
    for entry in retry_decision["keyword_filtered_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty", ocrFinalDiscarded=True)

    final_failed_entries = list(retry_decision["still_pending"]) + list(retry_decision.get("exhausted_entries") or [])
    for entry in final_failed_entries:
        update_message_state(
            channel_uuid,
            entry.get("feishuMsgId"),
            ocrStatus="ocr_failed",
            ocrAttempts=entry.get("attempts"),
            ocrFinalDiscarded=True,
        )

    ingest_messages = retry_decision["successful_messages"]
    successful_ocr_texts = retry_decision["successful_ocr_texts"]
    failed_requeue = []

    if ingest_messages:
        ok = ingest_to_msgflowweb(_HTTP, channel_uuid, ingest_messages, cfg)
        if ok:
            print(f"[OCR][failed] updated {len(ingest_messages)} message(s) in msgflowweb")
            for msg in ingest_messages:
                update_message_state(channel_uuid, msg.get("feishuMsgId"), ocrStatus="ocr_success", ocrFinalRecovered=True)
            if webhooks and _webhook_allowed(group_name):
                for msg in ingest_messages:
                    msg_id = msg.get("feishuMsgId")
                    texts = [text.strip() for text in successful_ocr_texts.get(msg_id, []) if text and text.strip()]
                    if not texts:
                        continue
                    time_str = _format_ocr_backfill_time(msg.get("createdAt"))
                    supplement = "[琛\n" + "\n\n".join(texts)
                    sent = _send_card(
                        supplement,
                        time_str,
                        webhooks,
                        task_tid,
                        group_name or "OCR琛ュ彂",
                        header_label=group_name,
                    )
                    update_message_state(channel_uuid, msg_id, ocrWebhookBackfillPushed=bool(sent))
        else:
            entry_by_key = {entry.get("imageKey"): entry for entry in batch if entry.get("imageKey")}
            for msg in ingest_messages:
                images = _coerce_ingest_images(msg.get("images"))
                for image in images:
                    original = entry_by_key.get(image.get("imageKey"))
                    if original:
                        failed_requeue.append(original)

    _save_ocr_failed_outbox_preserving_new(channel_uuid, queue, rest + failed_requeue)


def _parse_cursor(cur_path):
    """Backward-compatible local alias for cursor reads."""
    return parse_cursor_file(cur_path)


def _write_cursor(cur_path, msg_id, create_time_str):
    """Backward-compatible local alias for cursor writes."""
    write_cursor_file(cur_path, msg_id, create_time_str)


def _normalize_chat_ids(raw_chat_ids):
    """将 chat_ids 规范化为 list[dict],支持旧格式 [str] 和新格式 [{chat_id, chat_group_name}]。"""
    return normalize_worker_chat_ids(raw_chat_ids)


def process_task(tid, task, filters, notify_ids=None, cfg=None):
    """
    处理一个 Task(支持多 chat_ids + 多 webhooks)。
    每个 chat_id 独立拉取、独立 cursor,按空行分段推送至所有 webhooks。
    """
    group_name = task.get("group_name", "task")
    webhooks = task.get("webhooks", [])
    raw_chat_ids = task.get("chat_ids", [])
    normalized = _normalize_chat_ids(raw_chat_ids)
    init_time = task.get("init_time", "")
    ts = parse_init_time_timestamp(init_time)

    channel_uuid = task.get("channelUuid", "")
    total_count = 0
    ingest_queue = load_ingest_outbox(channel_uuid) if channel_uuid else []

    ingest_batch_size = normalize_ingest_batch_size(cfg)

    def ingest_flush(force=False):
        if not force and len(ingest_queue) < ingest_batch_size:
            save_ingest_outbox(channel_uuid, ingest_queue)
            return True
        ok = flush_ingest_queue(_HTTP, channel_uuid, ingest_queue, cfg)
        save_ingest_outbox(channel_uuid, ingest_queue)
        return ok

    for entry in normalized:
        chat_id = entry.get("chat_id")
        chat_group_name = entry.get("chat_group_name", group_name)  # 无 per-chat 名则用 task group_name
        cnt = _process_one_chat(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name, notify_ids, ingest_queue, ingest_flush)
        total_count += cnt

    print(f"[Task {tid}] {group_name} done. Sent {total_count} msgs across {len(normalized)} chat(s).")

    # 同步完成后推送到 msgflowweb
    if channel_uuid and ingest_queue:
        ingest_flush(force=True)
    if channel_uuid:
        # 改为 per-channel 锁(不再全局串行):不同频道可并行 OCR,同一频道仍互斥避免重复处理。
        # 全局速率由 ocr_engine 的跨进程限流器(RPM/TPM)统一控制,不再靠全局租约卡并发。
        with _chat_file_lock(f"ocr_{channel_uuid}") as ocr_acquired:
            if ocr_acquired:
                _ocr_chat_id = normalized[0].get("chat_id") if normalized else None
                _process_ocr_retry_outbox(channel_uuid, cfg, filters, tid, webhooks=webhooks,
                                          group_name=group_name, chat_id=_ocr_chat_id, notify_ids=notify_ids)
                _process_ocr_failed_outbox(
                    channel_uuid,
                    cfg,
                    filters,
                    tid,
                    webhooks=webhooks,
                    group_name=group_name,
                    chat_id=_ocr_chat_id,
                )
            else:
                print(f"[OCR][retry] channel OCR busy, skip channel={channel_uuid}")


def _process_one_chat(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name=None, notify_ids=None, ingest_queue=None, ingest_flush=None):
    with _chat_file_lock(chat_id) as acquired:
        if not acquired:
            print(f"[{tid}] Chat {chat_id} is locked by another worker, skipping this cycle")
            return 0
        return _process_one_chat_locked(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name, notify_ids, ingest_queue, ingest_flush)


def _process_one_chat_locked(tid, task, chat_id, group_name, webhooks, ts, filters, chat_group_name=None, notify_ids=None, ingest_queue=None, ingest_flush=None):
    """处理单个 chat_id 的消息拉取与推送
    chat_group_name: 用于多 chat_id 时卡片头部的来源群名称显示"""
    cur = STATE_DIR / f"{chat_id}_cursor.txt"
    tmp = STATE_DIR / f"{chat_id}_processed.tmp"

    last_id, last_ct = parse_cursor_file(cur)
    last_id = last_id or ""
    last_ct = last_ct or ""

    if not last_id:
        # 首次运行:用 init_time 找到 >= init_time 的最早消息作为起点
        if init_time := task.get("init_time", "") and ts:
            print(f"[{tid}] First run for chat {chat_id}, finding start from init_time={init_time} (ts={ts})...")
            r = run_lark("get", "/open-apis/im/v1/messages", params={
                "container_id_type": "chat",
                "container_id": chat_id,
                "page_size": 1,
                "sort_type": "ByCreateTimeAsc",
                "card_msg_content_type": "raw_card_content",
                "with_sender_name": "true",
                "start_time": str(ts)
            }, timeout=20)
            items = r.get("data", {}).get("items", [])
            if r.get("code") == 0 and items:
                last_id = items[0]["message_id"]
                last_ct = items[0].get("create_time", "") or ""
                print(f"[{tid}] Chat {chat_id} start from init_time: msg_id={last_id}, ct={last_ct}")
                # 立即写 cursor（只接受数字格式的 create_time，字符串格式跳过）
                if write_valid_cursor_file(cur, last_id, last_ct):
                    print(f"[{tid}] Chat {chat_id} cursor written: {last_id}|{last_ct}")
                else:
                    print(f"[{tid}] Chat {chat_id} init_time msg has no valid create_time (got: {last_ct!r}), will use page_token later")
            else:
                print(f"[{tid}] Chat {chat_id} init_time query failed: code={r.get('code')}")
            if check_auth_error(r):
                send_notify(f"🔑 Task {tid} Auth Expired\n\n{group_name}\n需要重新登录 lark-cli auth login", notify_ids=notify_ids)
                sys.exit(1)
        else:
            # cursor 丢失且无 init_time：拉取最新消息，用其 msg_id 和 create_time 作为 cursor
            print(f"[{tid}] Chat {chat_id} no cursor, no init_time - fetching latest message...")
            r_latest = run_lark("get", "/open-apis/im/v1/messages", params={
                "container_id_type": "chat",
                "container_id": chat_id,
                "page_size": 1,
                "sort_type": "ByCreateTimeDesc",
                "card_msg_content_type": "raw_card_content",
                "with_sender_name": "true",
            }, timeout=15)
            items_latest = r_latest.get("data", {}).get("items", [])
            if r_latest.get("code") == 0 and items_latest:
                latest_item = items_latest[0]
                last_id = latest_item["message_id"]
                last_ct = latest_item.get("create_time", "")
                # 立即写入 cursor，防止下次重启再丢失
                if write_valid_cursor_file(cur, last_id, last_ct):
                    print(f"[{tid}] Chat {chat_id} cursor restored: msg_id={last_id}, ct={last_ct}")
                    return 0  # 只建立 cursor，不处理历史消息
            elif check_auth_error(r_latest):
                send_notify(f"🔑 Task {tid} Auth Expired\n\n{group_name}\n需要重新登录 lark-cli auth login", notify_ids=notify_ids)
                sys.exit(1)
            else:
                print(f"[{tid}] Chat {chat_id} failed to fetch latest message, skipping")
                return 0

    tmp.write_text(last_id, encoding="utf-8")
    has_more = True
    page = ""
    count = 0
    header_label = chat_group_name if len(_normalize_chat_ids(task.get("chat_ids", []))) > 1 else None
    ingest_only = bool(task.get("channelUuid")) and not webhooks
    push_required = bool(webhooks and _webhook_allowed(group_name))

    # 续跑：用 cursor 中存储的 create_time（不需要查 API）
    # 只接受数字格式（13 位毫秒时间戳），字符串格式（如 "2026-05-29 15:20"）则降级用 ts 或 start_time
    start_time_str = initial_message_start_time(last_ct, ts)
    if start_time_str:
        print(f"[{tid}] Chat {chat_id} resume from cursor ct={last_ct}, start_time={start_time_str}")
    while has_more:
        p, start_time_str = build_message_list_params(chat_id, page, start_time_str)

        # ??????start_time ? page_token ???????? messages list API
        # ???? API ??????????????
        if has_invalid_message_list_params(p):
            send_notify(f"?? Task {tid} {group_name} ??? start_time ? page_token???????", notify_ids=notify_ids)
            raise RuntimeError(f"[Bug] Chat {chat_id} ?? start_time + page_token ? messages list API")

        r = run_lark("get", "/open-apis/im/v1/messages", params=p, timeout=15)
        if r.get("code") != 0:
            err_msg = f"API err {r.get('code')}: {r.get('msg', '')}"
            print(f"[{tid}] Chat {chat_id} {err_msg}")
            if is_transient_lark_network_error(r):
                print(f"[{tid}] Chat {chat_id} transient Lark network error, skip notify this cycle")
                break
            if is_rate_limit_error(r):
                # 被开放平台限频了。这一轮不要再撞，也不要每个频道各发一条通知 ——
                # 上百个频道一起来就是通知风暴，而且限频是全局的、单频道的问题。
                cooldown = rate_limit_cooldown_seconds(r)
                get_limiter().cooldown(cooldown)
                print(
                    f"[{tid}] Chat {chat_id} rate limited by Lark "
                    f"({err_msg}); global cooldown {cooldown}s, skip notify this cycle"
                )
                break
            if check_auth_error(r):
                send_notify(f"🔑 Task {tid} Auth Expired\n\n{group_name}\n需要重新登录 lark-cli auth login", notify_ids=notify_ids)
                break
            send_notify(f"❌ Task {tid} / Chat {chat_id} API Error\n\n{group_name}\n{err_msg}", notify_ids=notify_ids)
            break

        items = r.get("data", {}).get("items", [])
        if not items:
            has_more = False
            break

        retry_page = False
        for item in items:
            msg_id = item.get("message_id", "")
            ct = item.get("create_time", "") or ""
            ymd_hms = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ct[:10]))) if ct.isdigit() and len(ct) >= 13 else "??:??"
            channel_uuid = task.get("channelUuid")
            update_message_state(channel_uuid, msg_id, fetched=True, fetchedAt=ymd_hms)
            print(f"[{tid}] __FETCHED__ msg={msg_id}")

            body_content = get_message_body_content(item)
            msg_type = item.get("msg_type", "")
            card_time = extract_card_message_time(body_content) if msg_type == "interactive" else None

            # Handle <card> format for interactive messages
            if msg_type == "interactive" and isinstance(body_content, str) and '<card>' in body_content:
                # Remove <card> tags and use the content directly
                body_content = re.sub(r'</?card>', '', body_content).strip()

            text_parts, image_keys, raw_links = extract_text_and_images(body_content)
            raw_text_for_check = "".join(text_parts)
            placeholder_only = is_feishu_placeholder(raw_text_for_check) and bool(image_keys)
            raw_text_for_check = normalize_image_placeholder_text(raw_text_for_check)
            # 行尾的「图片」（和文字同一行）是飞书给那张图的占位符 —— 入库前清掉。
            # 只有确实带图时才清，正文里正常的「图片」不动。
            raw_text_for_check = strip_inline_image_placeholders(raw_text_for_check, bool(image_keys))
            if placeholder_only:
                print(f"[{tid}] Chat {chat_id} Feishu placeholder detected; deferring ingest until OCR: msg={_log_msg_id(msg_id)}")
                raw_text_for_check = ""

            ocr_enabled = task.get("ocr_enabled", True)

            # 图片处理：OCR 或跳过（频道级 ocr_enabled=False）
            img_ocr_results = {}  # {img_key: ocr_text}
            skip_ocr = not ocr_enabled
            ocr_retry_enabled = bool(image_keys and not skip_ocr)

            if image_keys:
                if skip_ocr:
                    print(f"[{tid}] Chat {chat_id} skip OCR (ocr disabled for channel) for msg={_log_msg_id(msg_id)}")
                else:
                    print(f"[{tid}] Chat {chat_id} queued OCR async for msg: {msg_id} images={len(image_keys)}")
                for ik in image_keys:
                    img_ocr_results[ik] = None

            final_text = build_final_message_text(raw_text_for_check, image_keys, img_ocr_results)
            has_structured_payload = has_structured_message_payload(image_keys, raw_links)

            # 没有文字、有效 OCR、图片、链接 → 跳过（不可能正常消息）
            if should_skip_empty_raw_message(final_text, image_keys, raw_links) and not placeholder_only:
                body_preview = body_content.replace("\n", "\\n")[:240] if isinstance(body_content, str) else repr(body_content)[:240]
                print(f"[{tid}] Chat {chat_id} empty message, skipping: msg={msg_id} type={msg_type} body={body_preview!r}")
                if msg_id:
                    _write_cursor(cur, msg_id, ct)
                continue

            # ============================================================
            # filter_content 前缀过滤（在 OCR 之后、发送卡片之前）
            # ============================================================
            filter_content = task.get("filter_content")
            if filter_content:
                if not final_text:
                    print(f"[{tid}] Chat {chat_id} filter_content cannot match empty text, discarding: msg={msg_id}")
                    if msg_id:
                        _write_cursor(cur, msg_id, ct)
                    continue
                if not message_matches_filter_content(final_text, filter_content):
                    print(f"[{tid}] Chat {chat_id} filter_content not matched, discarding: msg={msg_id} raw={final_text[:60]!r}")
                    if msg_id:
                        _write_cursor(cur, msg_id, ct)
                    continue

            task_keywords = task.get("keywords", [])
            if contains_any_keyword(final_text, task_keywords):
                print(f"[{tid}] Chat {chat_id} channel keyword matched; discarding message: msg={_log_msg_id(msg_id)}")
                if msg_id:
                    _write_cursor(cur, msg_id, ct)
                continue

            # Global keywords clean content; channel blacklists were handled above.
            global_keywords = filters.get("keywords", [])

            clean = clean_text(final_text, kws=global_keywords)

            # NOTE: 百度网盘链接过滤已禁用，现在允许这些链接进入 ingestdb
            # if contains_baidu_pan_content(final_text, raw_links):
            #     print(f"[{tid}] Chat {chat_id} pan.baidu.com notify-only skip: msg={_log_msg_id(msg_id)}")
            #     send_notify(
            #         build_baidu_pan_notify_text(
            #             group_name,
            #             msg_id,
            #             content=final_text,
            #             raw_links=raw_links,
            #         ),
            #         notify_ids=notify_ids,
            #     )
            #     if msg_id:
            #         _write_cursor(cur, msg_id, ct)
            #     continue

            skip_ingest_only = contains_vip_publish_group_content(clean)
            if skip_ingest_only:
                print(
                    f"[{tid}] Chat {chat_id} VIP????? skip ingest only: "
                    f"msg={_log_msg_id(msg_id)}"
                )

            # ???????????????/????????? OCR/???????
            if should_discard_empty_clean_message(clean, image_keys, raw_links):
                print(f"[{tid}] Chat {chat_id} cleaned text empty (filtered URL only), discarding: msg={_log_msg_id(msg_id)}")
                if msg_id:
                    _write_cursor(cur, msg_id, ct)
                continue

            ingest_links, clean_link_count = collect_ingest_links(raw_links, clean, final_text)
            if ingest_links:
                print(
                    f"[{tid}] Chat {chat_id} ingest links msg={msg_id} "
                    f"raw={len(raw_links)} clean={clean_link_count} total={len(ingest_links)}"
                )

            # Queue OCR independently of the initial message ingest. Placeholder-only
            # messages must reach OCR, but their fallback text must never enter the DB.
            channel_uuid = task.get("channelUuid")
            created_at_iso = message_created_at_iso(ct, card_time=card_time)
            ingested_at_iso = current_utc_iso()
            failed_ocr_entries, skipped_self_sufficient = build_failed_ocr_retry_entries(
                msg_id,
                image_keys,
                img_ocr_results,
                clean,
                created_at_iso,
                ocr_retry_enabled,
                ingested_at=ingested_at_iso,
            )
            if skipped_self_sufficient:
                print(f"[{tid}] Chat {chat_id} skipped {skipped_self_sufficient} image(s) (text self-sufficient): msg={_log_msg_id(msg_id)}")
            # DB ingest and webhook are independent; store each Feishu message once.
            if ingest_queue is not None and channel_uuid and not skip_ingest_only and not placeholder_only:
                ingest_payload, _, _ = build_message_ingest_payload(
                    msg_id,
                    clean,
                    ct,
                    image_keys,
                    ocr_retry_enabled,
                    img_ocr_results,
                    ingest_links,
                    card_time=card_time,
                    ingested_at=ingested_at_iso,
                )
                ingest_queue.append(ingest_payload)
                update_message_state(
                    channel_uuid,
                    msg_id,
                    ingestQueued=True,
                    **({"ocrStatus": "ocr_pending"} if ocr_retry_enabled else {}),
                )
                _enqueue_ocr_retry_entries(
                    channel_uuid,
                    filter_terminal_ocr_entries(
                        failed_ocr_entries, _MSGFLOW_API_BASE, _MSGFLOW_INGEST_TOKEN, session=_HTTP
                    ),
                )
                if ingest_flush is not None:
                    ingest_flush()
            elif channel_uuid and not skip_ingest_only and placeholder_only:
                _enqueue_ocr_retry_entries(
                    channel_uuid,
                    filter_terminal_ocr_entries(
                        failed_ocr_entries, _MSGFLOW_API_BASE, _MSGFLOW_INGEST_TOKEN, session=_HTTP
                    ),
                )

            # 拆分段落，逐段发卡
            push_failed = False
            push_attempted = False
            paragraphs = split_paragraphs(clean) if clean else []
            for para_idx, para in enumerate(paragraphs):
                # 判断文本是否已含时间格式（避免重复加时间 head）
                # 匹配纯时间格式如 2026-05-29 15:24:42 或 2026-05-29 15:24
                skip_time_head = message_has_time_head(para)
                if push_required:
                    push_attempted = True
                    ok = _send_card(para, ymd_hms, webhooks, tid, group_name, header_label=header_label, skip_time_head=skip_time_head)
                    if not ok:
                        push_failed = True
                        print(f"[{tid}] __PUSH_FAIL__")
                        update_message_state(task.get("channelUuid"), msg_id, pushed=False)
                        send_notify(f"❌ Task {tid} Webhook Fail\n\n{group_name}\nmsg_id={msg_id}", notify_ids=notify_ids)
                    else:
                        print(f"[{tid}] __PUSH_OK__")
                else:
                    print(f"[{tid}] __PUSH_SKIP__ no webhook configured")
                count += 1
                print(f"[{tid}] Chat {chat_id} sent card: msg={_log_msg_id(msg_id)}")

            if push_attempted:
                update_message_state(
                    task.get("channelUuid"),
                    msg_id,
                    pushed=not push_failed,
                )

            # 每条消息处理完成后写入 cursor
            if msg_id and should_advance_after_delivery(push_required and push_attempted, push_failed):
                _write_cursor(cur, msg_id, ct)
            elif msg_id:
                print(f"[{tid}] Chat {chat_id} cursor deferred after webhook failure: msg={_log_msg_id(msg_id)}")
                retry_page = True
                break
        if retry_page:
            print(f"[{tid}] Chat {chat_id} stopping page after delivery failure; page will retry")
            break
        page = r.get("data", {}).get("page_token", "")
        has_more = r.get("data", {}).get("has_more", False)
        if not has_more:
            break
        time.sleep(0.2)

    return count


def run_task(tid, task, cfg, filters=None, notify_user_id=None):
    """跑一个 task，返回退出码。

    单独抽出来，是为了让批处理能**在进程内**直接调用它 ——
    以前每个频道都要 spawn 一个 python 解释器：98 个频道就是 98 次
    解释器启动，每次约 0.22s CPU、150MB 内存。在 2 核的机器上，
    这是采集侧最大的单项开销。

    进程内调用时，输出由调用方按线程捕获：批处理汇要是解析 worker 的
    输出标记算出来的，多个任务并行时输出会串。
    """
    _set_msgflow_api(cfg)
    flt = filters if filters is not None else cfg.get("global_filters", {})
    notify_ids = notify_user_id
    if notify_ids is None:
        notify_ids = cfg.get("notify_user_id") or []
        if isinstance(notify_ids, str):
            notify_ids = [notify_ids]
    try:
        print(f"Task {tid} running...")
        process_task(tid, task, flt, notify_ids=notify_ids, cfg=cfg)
        return 0
    except Exception as e:
        import traceback
        tb_str = ""
        try:
            tb_str = "\n".join(traceback.format_exception(type(e), e, e.__traceback__))
        except Exception:
            tb_str = str(e)
        err_msg = f"[Task {tid} CRASH] {type(e).__name__}: {e}\n{tb_str[:500]}"
        print(err_msg, file=sys.stderr)
        send_notify(f"❌ Task {tid} Failed\n\n{err_msg[:500]}", notify_ids=notify_ids)
        return 1


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else None
    with open(CONFIG_FILE, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    notify_user_id = cfg.get("notify_user_id") or []
    if isinstance(notify_user_id, str):
        notify_user_id = [notify_user_id]
    for i, t in enumerate(cfg.get("tasks", [])):
        tid = i + 1
        if target and int(target) != tid:
            continue
        run_task(tid, t, cfg, notify_user_id=notify_user_id)


if __name__ == "__main__":
    main()
