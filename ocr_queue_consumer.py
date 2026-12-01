#!/usr/bin/env python3
"""Independent OCR queue consumer."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import requests

from ingest_client import ingest_to_msgflowweb, sync_terminal_ocr_statuses
from lease_lock import chat_file_lock
from notifier import send_notify as _send_notify_impl
from ocr_admin_reprocess import report_admin_reprocess_entries
from ocr_image_pipeline import build_ocr_failure_results, download_images_batch, has_ocr_text
from ocr_retry_pipeline import process_ocr_retry_results
from state_store import (
    STATE_DIR,
    list_ocr_failed_outbox_channels,
    list_ocr_retry_outbox_channels,
    load_ocr_failed_outbox,
    load_ocr_retry_outbox,
    save_ocr_failed_outbox,
    save_ocr_retry_outbox,
    drop_expired_ocr_entries,
    update_message_state,
)
from webhook_sender import send_card_with_context as _send_card, webhook_allowed as _webhook_allowed
from worker_message_pipeline import (
    build_baidu_pan_notify_text,
    contains_baidu_pan_content,
)
from worker_ocr_backfill import (
    build_failed_status_ingest_messages,
    coerce_ingest_images,
    format_ocr_backfill_time,
    log_msg_id,
)
from worker_ocr_outbox import enqueue_ocr_retry_entries, save_ocr_retry_outbox_preserving_new

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"
DEFAULT_IDLE_SLEEP_SEC = float(os.environ.get("OCR_QUEUE_IDLE_SLEEP_SEC", "3"))
DEFAULT_BUSY_SLEEP_SEC = float(os.environ.get("OCR_QUEUE_BUSY_SLEEP_SEC", "0.5"))
DEFAULT_ERROR_SLEEP_SEC = float(os.environ.get("OCR_QUEUE_ERROR_SLEEP_SEC", "5"))
_CHANNEL_WINDOW_CURSOR = 0

_HTTP = requests.Session()
_HTTP.mount("http://", requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50))
_HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50))
_FAILED_CHANNEL_WINDOW_CURSOR = 0


def _resolve_consumer_shard():
    count_raw = os.environ.get("OCR_QUEUE_CONSUMER_COUNT", "1")
    index_raw = os.environ.get("OCR_QUEUE_CONSUMER_INDEX", "0")
    try:
        count = max(1, int(count_raw))
    except Exception:
        count = 1
    try:
        index = int(index_raw)
    except Exception:
        index = 0
    if count <= 1:
        return 1, 0
    return count, index % count


CONSUMER_SHARD_COUNT, CONSUMER_SHARD_INDEX = _resolve_consumer_shard()
CONSUMER_LOCK_ID = (
    "ocr_queue_consumer"
    if CONSUMER_SHARD_COUNT <= 1
    else f"ocr_queue_consumer_{CONSUMER_SHARD_INDEX + 1:02d}of{CONSUMER_SHARD_COUNT:02d}"
)
CONSUMER_SHARD_LABEL = f"{CONSUMER_SHARD_INDEX + 1}/{CONSUMER_SHARD_COUNT}"


def _load_config():
    with open(CONFIG_FILE, encoding="utf-8-sig") as f:
        return json.load(f)


def _lease_owned_by_current_process():
    lease_path = STATE_DIR / f"{CONSUMER_LOCK_ID}.lease.json"
    try:
        data = json.loads(lease_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return False
    return int(data.get("ownerPid") or 0) == os.getpid()


def _normalize_notify_ids(value):
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _channel_in_consumer_shard(channel_uuid):
    if CONSUMER_SHARD_COUNT <= 1:
        return True
    digest = hashlib.sha1(str(channel_uuid).encode("utf-8")).digest()
    slot = int.from_bytes(digest[:8], "big") % CONSUMER_SHARD_COUNT
    return slot == CONSUMER_SHARD_INDEX


def _channel_runtime_map(cfg):
    runtime = {}
    for task in cfg.get("tasks", []):
        channel_uuid = str(task.get("channelUuid") or "").strip()
        if not channel_uuid:
            continue
        chat_ids = task.get("chat_ids") or []
        first_chat_id = None
        if isinstance(chat_ids, list):
            for item in chat_ids:
                if isinstance(item, dict):
                    first_chat_id = str(item.get("chat_id") or "").strip() or first_chat_id
                elif isinstance(item, str):
                    first_chat_id = item.strip() or first_chat_id
                if first_chat_id:
                    break
        runtime[channel_uuid] = {
            "group_name": task.get("group_name") or channel_uuid,
            "webhooks": task.get("webhooks") or [],
            "chat_id": first_chat_id,
        }
    return runtime


def _resolve_batch_size(cfg):
    for candidate in (cfg.get("ocr_queue_batch_size"), os.environ.get("OCR_QUEUE_BATCH_SIZE")):
        if candidate is None or candidate == "":
            continue
        try:
            parsed = int(candidate)
        except Exception:
            continue
        if parsed > 0:
            return parsed
    workers = max(1, int(os.environ.get("OCR_MAX_WORKERS", "8")))
    return max(8, workers * 2)


def _load_outbox_queues(list_channels, load_outbox):
    queues = {}
    for channel_uuid in list_channels():
        if not _channel_in_consumer_shard(channel_uuid):
            continue
        queue = load_outbox(channel_uuid)
        if queue:
            queues[channel_uuid] = queue
    return queues


def _load_pending_queues():
    return _load_outbox_queues(list_ocr_retry_outbox_channels, load_ocr_retry_outbox)


def _load_failed_queues():
    return _load_outbox_queues(list_ocr_failed_outbox_channels, load_ocr_failed_outbox)


def _channel_sort_key(item):
    channel_uuid, queue = item
    head = queue[0] if queue else {}
    created_at = str(head.get("createdAt") or "")
    attempts = int(head.get("attempts") or 0)
    return (created_at, attempts, channel_uuid)


def select_fair_ocr_jobs(queues_by_channel, batch_size, start_cursor=0):
    selected_by_channel = {}
    selected_flat = []
    channels = [channel_uuid for channel_uuid, queue in sorted(queues_by_channel.items(), key=_channel_sort_key) if queue]
    if channels:
        offset = start_cursor % len(channels)
        channels = channels[offset:] + channels[:offset]
    cursor = {channel_uuid: 0 for channel_uuid in channels}

    while len(selected_flat) < batch_size:
        progressed = False
        for channel_uuid in channels:
            queue = queues_by_channel.get(channel_uuid) or []
            idx = cursor[channel_uuid]
            if idx >= len(queue):
                continue
            entry = queue[idx]
            selected_by_channel.setdefault(channel_uuid, []).append(entry)
            selected_flat.append((channel_uuid, entry))
            cursor[channel_uuid] = idx + 1
            progressed = True
            if len(selected_flat) >= batch_size:
                break
        if not progressed:
            break

    return selected_by_channel, selected_flat


def merge_retry_queue_after_batch(rest, still_pending):
    """Keep new/unseen items ahead of transient retry items for the next pass."""
    return list(rest) + list(still_pending)


def _ocr_images_batch(image_key_to_b64, task_tid=None, ctx_by_key=None):
    if not image_key_to_b64:
        return {}
    keys = list(image_key_to_b64.keys())
    items = [(image_key_to_b64[image_key], image_key) for image_key in keys]
    contexts = None
    if ctx_by_key:
        contexts = [dict(ctx_by_key.get(image_key) or {}, image_key=image_key) for image_key in keys]
    from importlib import import_module

    ocr_mod = import_module("ocr_engine")
    results = ocr_mod.ocr_batch(items, task_tid=task_tid, contexts=contexts)
    return {image_key: text for image_key, text in zip(keys, results)}


def _minimax_only_images_batch(image_key_to_b64, task_tid=None, ctx_by_key=None):
    if not image_key_to_b64:
        return {}
    keys = list(image_key_to_b64.keys())
    items = [(image_key_to_b64[image_key], image_key) for image_key in keys]
    contexts = None
    if ctx_by_key:
        contexts = [dict(ctx_by_key.get(image_key) or {}, image_key=image_key) for image_key in keys]
    from importlib import import_module

    ocr_mod = import_module("ocr_engine")
    results = ocr_mod.ocr_minimax_only_batch(items, task_tid=task_tid, contexts=contexts)
    return {image_key: text for image_key, text in zip(keys, results)}


def _send_notify(text, notify_ids=None):
    _send_notify_impl(BASE_DIR, text, notify_ids=notify_ids)


def _build_failed_status_ingest_messages(entries):
    return build_failed_status_ingest_messages(entries)


def _sync_terminal_image_statuses(entries, cfg):
    return sync_terminal_ocr_statuses(_HTTP, entries, cfg)


def _ocr_max_pending_age_days():
    try:
        value = float(os.environ.get("OCR_MAX_PENDING_AGE_DAYS", "7"))
    except (TypeError, ValueError):
        value = 7.0
    return max(0.0, value)


def _discard_expired_ocr_entries(
    queues_by_channel, cfg, runtime_map, load_outbox, save_outbox, label, now=None
):
    """Close old local OCR entries in Web before removing them from the outbox.

    If the Web status update fails, the old entries stay on disk but are not
    selected for OCR in this pass; the next pass retries the status update.
    """
    if not queues_by_channel:
        return {}

    processable = {}
    max_age_days = _ocr_max_pending_age_days()
    for channel_uuid, queue in queues_by_channel.items():
        keep, expired = drop_expired_ocr_entries(
            queue, max_age_days=max_age_days, now=now
        )
        if not expired:
            processable[channel_uuid] = queue
            continue

        terminal_entries = [dict(entry, terminalReason="failed") for entry in expired]
        if not _sync_terminal_image_statuses(terminal_entries, cfg):
            print(
                f"[OCR][expired] status sync failed; skipping old entries this pass "
                f"channel={channel_uuid} label={label} count={len(expired)}"
            )
            continue

        for entry in expired:
            update_message_state(
                channel_uuid,
                entry.get("feishuMsgId") or entry.get("messageId"),
                ocrStatus="ocr_expired",
                ocrTerminalReason="expired_7d",
                ocrFinalDiscarded=True,
            )

        result = save_ocr_retry_outbox_preserving_new(
            channel_uuid,
            queue,
            keep,
            load_outbox,
            save_outbox,
        )
        processable[channel_uuid] = result["entries"]
        print(
            f"[OCR][expired] discarded {len(expired)} old image(s) "
            f"channel={channel_uuid} label={label} age_days={max_age_days:g}"
        )
    return {channel: queue for channel, queue in processable.items() if queue}


def _record_terminal_download_failures(channel_uuid, entries, cfg, group_name):
    if not entries:
        return
    for entry in entries:
        reason = entry.get("terminalReason") or "download_failed"
        msg_id = entry.get("feishuMsgId")
        update_message_state(
            channel_uuid,
            msg_id,
            ocrStatus=f"ocr_{reason}",
            ocrTerminalReason=reason,
            ocrAttempts=entry.get("attempts"),
        )
        print(
            f"[OCR][terminal] channel={group_name} reason={reason} "
            f"msg={log_msg_id(msg_id)} image_key={entry.get('imageKey')}"
        )
    if not _sync_terminal_image_statuses(entries, cfg):
        print(f"[OCR][terminal] batch status sync incomplete channel={channel_uuid}")
    messages = _build_failed_status_ingest_messages(entries)
    if messages and not ingest_to_msgflowweb(_HTTP, channel_uuid, messages, cfg):
        print(
            f"[OCR][terminal] failed to sync failed image status "
            f"channel={channel_uuid} messages={len(messages)}"
        )
    for reason in {entry.get("terminalReason") for entry in entries if entry.get("terminalReason")}:
        report_admin_reprocess_entries(
            [entry for entry in entries if entry.get("terminalReason") == reason],
            "failed",
            reason,
            config_file=CONFIG_FILE,
        )


def _push_webhook_backfill(channel_uuid, group_name, webhooks, successful_ocr_texts, ingest_messages, task_tid):
    if not webhooks or not _webhook_allowed(group_name):
        return
    for msg in ingest_messages:
        msg_id = msg.get("feishuMsgId")
        texts = [text.strip() for text in successful_ocr_texts.get(msg_id, []) if text and text.strip()]
        if not texts:
            continue
        time_str = format_ocr_backfill_time(msg.get("createdAt"))
        supplement = "[补发]\n" + "\n\n".join(texts)
        sent = _send_card(
            supplement,
            time_str,
            webhooks,
            task_tid or 0,
            group_name or channel_uuid,
            header_label=group_name,
        )
        update_message_state(channel_uuid, msg_id, ocrWebhookBackfillPushed=bool(sent))
        if sent:
            print(f"[OCR][consumer] webhook backfill pushed channel={channel_uuid} msg={log_msg_id(msg_id)}")
        else:
            print(f"[OCR][consumer] webhook backfill failed channel={channel_uuid} msg={log_msg_id(msg_id)}")


def _handle_channel_batch(channel_uuid, queue, batch, retry_results, cfg, filters, runtime, notify_ids, task_tid=None):
    if not batch:
        return 0

    group_name = runtime.get("group_name") or channel_uuid
    webhooks = runtime.get("webhooks") or []
    rest = queue[len(batch):]

    import ocr_engine as _ocr_eng

    no_text_marker = getattr(_ocr_eng, "NO_TEXT", None)
    retry_later_marker = getattr(_ocr_eng, "_OCR_RETRY_LATER", None)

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
    #         f"[OCR][consumer] DROP pan_notify_only channel={group_name} "
    #         f"msg={log_msg_id(entry.get('feishuMsgId'))} image_key={entry.get('imageKey')}"
    #     )
    #     _send_notify(
    #         build_baidu_pan_notify_text(
    #             group_name,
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
        no_text_marker=no_text_marker,
        retry_later_markers=[retry_later_marker] if retry_later_marker else None,
    )
    terminal_entries = (
        retry_decision.get("resource_deleted_entries", [])
        + retry_decision.get("resource_permission_failed_entries", [])
    )
    _record_terminal_download_failures(channel_uuid, terminal_entries, cfg, group_name)

    for entry in retry_decision["no_text_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty")
    failed_ocr_entries = retry_decision["still_pending"]
    for entry in failed_ocr_entries:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_failed", ocrAttempts=entry["attempts"])
    # 到达 OCR_MAX_ATTEMPTS 的条目:降级进 failed outbox(低频重试层),
    # 不再占用主重试队列,防止无限循环把 OCR 配额吃光。
    exhausted_entries = retry_decision.get("exhausted_entries") or []
    for entry in exhausted_entries:
        update_message_state(
            channel_uuid, entry.get("feishuMsgId"),
            ocrStatus="ocr_failed", ocrAttempts=entry.get("attempts"),
        )
    if exhausted_entries:
        print(
            f"[OCR][consumer] {len(exhausted_entries)} image(s) hit max attempts "
            f"channel={group_name}, demoted to failed outbox"
        )
    for entry in retry_decision["filtered_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty")

    ingest_messages = retry_decision["successful_messages"]
    successful_ocr_texts = retry_decision["successful_ocr_texts"]
    main_requeue = []

    if ingest_messages:
        print(f"[OCR][ingest][START] Ingesting {len(ingest_messages)} message(s) to database channel={channel_uuid}")
        for i, msg in enumerate(ingest_messages):
            print(f"[OCR][ingest][MSG] [{i+1}/{len(ingest_messages)}] feishuMsgId={msg.get('feishuMsgId')} images={len(coerce_ingest_images(msg.get('images')))} content_len={len(msg.get('content', ''))}")

        ok = ingest_to_msgflowweb(_HTTP, channel_uuid, ingest_messages, cfg)

        if ok:
            print(f"[OCR][ingest][SUCCESS] Updated {len(ingest_messages)} message(s) in database channel={channel_uuid}")
            successful_entries = []
            for msg in ingest_messages:
                msg_id = msg.get("feishuMsgId")
                print(f"[OCR][ingest][UPDATE_STATE] Setting ocrStatus=ocr_success for msg={log_msg_id(msg_id)}")
                update_message_state(channel_uuid, msg_id, ocrStatus="ocr_success")
                for image in coerce_ingest_images(msg.get("images")):
                    original = entry_by_key.get(image.get("imageKey"))
                    if original:
                        successful_entries.append(original)
                        print(f"[OCR][ingest][IMAGE_SUCCESS] imageKey={image.get('imageKey')} msg={log_msg_id(msg_id)}")
            report_admin_reprocess_entries(
                successful_entries,
                "success",
                config_file=CONFIG_FILE,
            )
            print(f"[OCR][ingest][WEBHOOK] Pushing webhook backfill for {len(ingest_messages)} message(s)")
            _push_webhook_backfill(
                channel_uuid,
                group_name,
                webhooks,
                successful_ocr_texts,
                ingest_messages,
                task_tid=task_tid,
            )
        else:
            print(f"[OCR][ingest][FAILED] Failed to ingest {len(ingest_messages)} message(s) to database channel={channel_uuid}")
            for msg in ingest_messages:
                msg_id = msg.get("feishuMsgId")
                print(f"[OCR][ingest][REQUEUE] Re-queueing msg={log_msg_id(msg_id)} for retry")
                for image in coerce_ingest_images(msg.get("images")):
                    original = entry_by_key.get(image.get("imageKey"))
                    if original:
                        main_requeue.append(original)

    if failed_ocr_entries or exhausted_entries:
        enqueue_ocr_retry_entries(
            channel_uuid,
            list(failed_ocr_entries) + list(exhausted_entries),
            load_ocr_failed_outbox,
            save_ocr_failed_outbox,
        )

    result = save_ocr_retry_outbox_preserving_new(
        channel_uuid,
        queue,
        merge_retry_queue_after_batch(rest, main_requeue),
        load_ocr_retry_outbox,
        save_ocr_retry_outbox,
    )
    if result["preserved"]:
        print(f"[OCR][consumer] preserved {result['preserved']} concurrently queued image(s) channel={channel_uuid}")
    return len(batch)


def _handle_failed_channel_batch(channel_uuid, queue, batch, retry_results, cfg, filters, runtime, task_tid=None):
    if not batch:
        return 0

    group_name = runtime.get("group_name") or channel_uuid
    webhooks = runtime.get("webhooks") or []
    rest = queue[len(batch):]
    entry_by_key = {entry.get("imageKey"): entry for entry in batch if entry.get("imageKey")}

    import ocr_engine as _ocr_eng

    no_text_marker = getattr(_ocr_eng, "NO_TEXT", None)
    retry_later_marker = getattr(_ocr_eng, "_OCR_RETRY_LATER", None)
    rejected_marker = getattr(_ocr_eng, "_OCR_PROVIDER_REJECTED", None)

    # 供应商内容安全拒绝：这一层是 minimax-only，再问一次还是同样的拒绝。
    # 当成终态（不再回队列），并记下为什么。
    if rejected_marker:
        for entry in batch:
            key = entry.get("imageKey")
            if not key or retry_results.get(key) != rejected_marker:
                continue
            _ocr_log(
                f"[msg_id={entry.get('feishuMsgId')}] failed_queue provider rejected "
                f"(provider_rejected_sensitive); 不再重试",
                "WARN",
                task_tid,
            )
            retry_results[key] = no_text_marker

    retry_decision = process_ocr_retry_results(
        batch,
        retry_results,
        filters,
        no_text_marker=no_text_marker,
        retry_later_markers=[retry_later_marker] if retry_later_marker else None,
    )
    terminal_entries = (
        retry_decision.get("resource_deleted_entries", [])
        + retry_decision.get("resource_permission_failed_entries", [])
    )
    _record_terminal_download_failures(channel_uuid, terminal_entries, cfg, group_name)

    for entry in retry_decision["no_text_entries"]:
        update_message_state(channel_uuid, entry.get("feishuMsgId"), ocrStatus="ocr_empty", ocrFinalDiscarded=True)
    for entry in retry_decision["filtered_entries"]:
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

    failed_status_messages = _build_failed_status_ingest_messages(
        list(retry_decision["no_text_entries"])
        + list(retry_decision["filtered_entries"])
        + list(final_failed_entries)
    )
    if failed_status_messages:
        ok = ingest_to_msgflowweb(_HTTP, channel_uuid, failed_status_messages, cfg)
        if ok:
            print(
                f"[OCR][failed] synced {len(failed_status_messages)} failed-status message(s) "
                f"channel={channel_uuid}"
            )
            report_admin_reprocess_entries(
                list(retry_decision["no_text_entries"]),
                "failed",
                "ocr_no_text",
                config_file=CONFIG_FILE,
            )
            report_admin_reprocess_entries(
                list(retry_decision["filtered_entries"]),
                "failed",
                "ocr_filtered",
                config_file=CONFIG_FILE,
            )
            report_admin_reprocess_entries(
                list(final_failed_entries),
                "failed",
                "ocr_final_failed",
                config_file=CONFIG_FILE,
            )
        else:
            print(
                f"[OCR][failed] failed-status sync failed "
                f"channel={channel_uuid} count={len(failed_status_messages)}"
            )

    ingest_messages = retry_decision["successful_messages"]
    successful_ocr_texts = retry_decision["successful_ocr_texts"]
    failed_requeue = []

    if ingest_messages:
        ok = ingest_to_msgflowweb(_HTTP, channel_uuid, ingest_messages, cfg)
        if ok:
            print(f"[OCR][failed] updated {len(ingest_messages)} message(s) channel={channel_uuid}")
            successful_entries = []
            for msg in ingest_messages:
                update_message_state(channel_uuid, msg.get("feishuMsgId"), ocrStatus="ocr_success", ocrFinalRecovered=True)
                for image in coerce_ingest_images(msg.get("images")):
                    original = entry_by_key.get(image.get("imageKey"))
                    if original:
                        successful_entries.append(original)
            report_admin_reprocess_entries(
                successful_entries,
                "success",
                config_file=CONFIG_FILE,
            )
            _push_webhook_backfill(
                channel_uuid,
                group_name,
                webhooks,
                successful_ocr_texts,
                ingest_messages,
                task_tid=task_tid,
            )
        else:
            entry_by_key = {entry.get("imageKey"): entry for entry in batch if entry.get("imageKey")}
            for msg in ingest_messages:
                for image in coerce_ingest_images(msg.get("images")):
                    original = entry_by_key.get(image.get("imageKey"))
                    if original:
                        failed_requeue.append(original)

    result = save_ocr_retry_outbox_preserving_new(
        channel_uuid,
        queue,
        merge_retry_queue_after_batch(rest, failed_requeue),
        load_ocr_failed_outbox,
        save_ocr_failed_outbox,
    )
    if result["preserved"]:
        print(f"[OCR][failed] preserved {result['preserved']} concurrently queued image(s) channel={channel_uuid}")
    return len(batch)


def drain_ocr_queue_once(task_tid=None):
    global _CHANNEL_WINDOW_CURSOR
    import ocr_engine as _ocr_eng
    cfg = _load_config()
    filters = cfg.get("global_filters", {})
    notify_ids = _normalize_notify_ids(cfg.get("notify_user_id"))
    runtime_map = _channel_runtime_map(cfg)
    batch_size = _resolve_batch_size(cfg)
    queues_by_channel = _load_pending_queues()
    queues_by_channel = _discard_expired_ocr_entries(
        queues_by_channel,
        cfg,
        runtime_map,
        load_ocr_retry_outbox,
        save_ocr_retry_outbox,
        "retry",
    )
    if not queues_by_channel:
        return 0

    selected_by_channel, selected_flat = select_fair_ocr_jobs(
        queues_by_channel,
        batch_size=batch_size,
        start_cursor=_CHANNEL_WINDOW_CURSOR,
    )
    if not selected_flat:
        return 0
    channel_count = len([channel_uuid for channel_uuid, queue in queues_by_channel.items() if queue])
    if channel_count > 0:
        _CHANNEL_WINDOW_CURSOR = (_CHANNEL_WINDOW_CURSOR + len(selected_by_channel)) % channel_count

    print(
        f"[OCR][consumer][shard {CONSUMER_SHARD_LABEL}] draining channels={len(selected_by_channel)} "
        f"images={len(selected_flat)} backlog={sum(len(queue) for queue in queues_by_channel.values())}"
    )

    download_items = []
    ctx_by_key = {}
    for channel_uuid, entry in selected_flat:
        image_key = entry.get("imageKey")
        message_id = entry.get("feishuMsgId") or entry.get("messageId")
        if not image_key or not message_id:
            continue
        download_items.append((image_key, message_id))
        runtime = runtime_map.get(channel_uuid) or {}
        ctx_by_key[image_key] = {
            "channel_name": runtime.get("group_name") or channel_uuid,
            "channel_uuid": channel_uuid,
            "chat_id": runtime.get("chat_id"),
            "message_id": message_id,
            "attempts": int(entry.get("attempts") or 0),
        }

    if not download_items:
        return 0

    download_errors = {}
    key_to_b64 = download_images_batch(
        BASE_DIR, download_items, contexts=ctx_by_key, errors_out=download_errors
    )
    try:
        retry_results = _ocr_images_batch(key_to_b64, task_tid=task_tid, ctx_by_key=ctx_by_key)
        retry_results.update({
            key: reason for key, reason in download_errors.items()
            if reason in {"resource_deleted", "resource_permission_failed"}
        })
    except Exception as exc:
        print(f"[OCR][consumer] batch failed: {exc}")
        retry_results = build_ocr_failure_results(
            ctx_by_key,
            download_errors,
            getattr(_ocr_eng, "_OCR_RETRY_LATER", None),
        )

    processed = 0
    for channel_uuid, batch in selected_by_channel.items():
        queue = queues_by_channel.get(channel_uuid) or []
        runtime = runtime_map.get(channel_uuid) or {}
        channel_keys = {entry.get("imageKey") for entry in batch if entry.get("imageKey")}
        channel_results = {key: retry_results[key] for key in channel_keys if key in retry_results}
        processed += _handle_channel_batch(
            channel_uuid,
            queue,
            batch,
            channel_results,
            cfg,
            filters,
            runtime,
            notify_ids,
            task_tid=task_tid,
        )
    return processed


def drain_failed_ocr_queue_once(task_tid=None):
    global _FAILED_CHANNEL_WINDOW_CURSOR
    import ocr_engine as _ocr_eng

    cfg = _load_config()
    runtime_map = _channel_runtime_map(cfg)
    batch_size = _resolve_batch_size(cfg)
    queues_by_channel = _load_failed_queues()
    queues_by_channel = _discard_expired_ocr_entries(
        queues_by_channel,
        cfg,
        runtime_map,
        load_ocr_failed_outbox,
        save_ocr_failed_outbox,
        "failed",
    )

    has_minimax = getattr(_ocr_eng, "_has_minimax_key_source", lambda: False)()
    if not has_minimax:
        return 0

    filters = cfg.get("global_filters", {})
    if not queues_by_channel:
        return 0

    selected_by_channel, selected_flat = select_fair_ocr_jobs(
        queues_by_channel,
        batch_size=batch_size,
        start_cursor=_FAILED_CHANNEL_WINDOW_CURSOR,
    )
    if not selected_flat:
        return 0
    channel_count = len([channel_uuid for channel_uuid, queue in queues_by_channel.items() if queue])
    if channel_count > 0:
        _FAILED_CHANNEL_WINDOW_CURSOR = (_FAILED_CHANNEL_WINDOW_CURSOR + len(selected_by_channel)) % channel_count

    print(
        f"[OCR][failed][shard {CONSUMER_SHARD_LABEL}] draining channels={len(selected_by_channel)} "
        f"images={len(selected_flat)} backlog={sum(len(queue) for queue in queues_by_channel.values())}"
    )

    download_items = []
    ctx_by_key = {}
    for channel_uuid, entry in selected_flat:
        image_key = entry.get("imageKey")
        message_id = entry.get("feishuMsgId") or entry.get("messageId")
        if not image_key or not message_id:
            continue
        download_items.append((image_key, message_id))
        runtime = runtime_map.get(channel_uuid) or {}
        ctx_by_key[image_key] = {
            "channel_name": runtime.get("group_name") or channel_uuid,
            "channel_uuid": channel_uuid,
            "chat_id": runtime.get("chat_id"),
            "message_id": message_id,
            "attempts": int(entry.get("attempts") or 0),
        }

    if not download_items:
        return 0

    download_errors = {}
    key_to_b64 = download_images_batch(
        BASE_DIR, download_items, contexts=ctx_by_key, errors_out=download_errors
    )
    try:
        retry_results = _minimax_only_images_batch(key_to_b64, task_tid=task_tid, ctx_by_key=ctx_by_key)
        retry_results.update({
            key: reason for key, reason in download_errors.items()
            if reason in {"resource_deleted", "resource_permission_failed"}
        })
    except Exception as exc:
        print(f"[OCR][failed] batch failed: {exc}")
        retry_results = build_ocr_failure_results(
            ctx_by_key,
            download_errors,
            getattr(_ocr_eng, "_OCR_RETRY_LATER", None),
        )

    processed = 0
    for channel_uuid, batch in selected_by_channel.items():
        queue = queues_by_channel.get(channel_uuid) or []
        runtime = runtime_map.get(channel_uuid) or {}
        channel_keys = {entry.get("imageKey") for entry in batch if entry.get("imageKey")}
        channel_results = {key: retry_results[key] for key in channel_keys if key in retry_results}
        processed += _handle_failed_channel_batch(
            channel_uuid,
            queue,
            batch,
            channel_results,
            cfg,
            filters,
            runtime,
            task_tid=task_tid,
        )
    return processed


def run_loop(once=False):
    with chat_file_lock(STATE_DIR, CONSUMER_LOCK_ID) as acquired:
        if not acquired:
            print(f"[OCR][consumer][shard {CONSUMER_SHARD_LABEL}] another shard instance is active, exit")
            return 0
        print(f"[OCR][consumer][shard {CONSUMER_SHARD_LABEL}] started lock_id={CONSUMER_LOCK_ID}")
        while True:
            if not _lease_owned_by_current_process():
                print(f"[OCR][consumer][shard {CONSUMER_SHARD_LABEL}] lease lost, exit")
                return 0
            try:
                processed_main = drain_ocr_queue_once()
                processed_failed = drain_failed_ocr_queue_once()
                drained = processed_main + processed_failed
                if once:
                    return 0
                time.sleep(DEFAULT_IDLE_SLEEP_SEC if drained == 0 else DEFAULT_BUSY_SLEEP_SEC)
            except KeyboardInterrupt:
                return 0
            except Exception as exc:
                print(f"[OCR][consumer] loop error: {exc}")
                if once:
                    return 1
                time.sleep(DEFAULT_ERROR_SLEEP_SEC)


def main():
    once = "--once" in sys.argv[1:]
    sys.exit(run_loop(once=once))


if __name__ == "__main__":
    main()
