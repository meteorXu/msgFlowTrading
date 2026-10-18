import json
from collections import Counter, defaultdict
from pathlib import Path

from state_store import (
    STATE_DIR,
    atomic_write_json,
    list_ocr_failed_outbox_channels,
    list_ocr_retry_outbox_channels,
    load_ocr_failed_outbox,
    load_ocr_retry_outbox,
    message_state_path,
    read_json,
    save_ocr_failed_outbox,
    save_ocr_retry_outbox,
)
from worker_ocr_outbox import merge_ocr_retry_entries


TARGET_DATE = "2026-08-14"
BASE_DIR = Path(__file__).parent.resolve()
EVENTS_PATH = BASE_DIR / "logs" / f"ocr_events_{TARGET_DATE}.jsonl"
REPORT_PATH = BASE_DIR / "tmp_state" / f"ocr_requeue_report_{TARGET_DATE}.json"
FAIL_STATUSES = {"error", "failed"}


def load_today_failure_events():
    items = []
    by_image = {}
    if not EVENTS_PATH.exists():
        return items, by_image
    with EVENTS_PATH.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                event = json.loads(raw_line)
            except Exception:
                continue
            status = str(event.get("status") or "").strip().lower()
            if status not in FAIL_STATUSES:
                continue
            image_key = str(event.get("image_key") or "").strip()
            channel_uuid = str(event.get("channel_uuid") or "").strip()
            message_id = str(event.get("message_id") or "").strip()
            ts = str(event.get("ts") or "").strip()
            item = {
                "ts": ts,
                "status": status,
                "stage": str(event.get("stage") or "").strip(),
                "provider": str(event.get("provider") or "").strip(),
                "errorCode": str(event.get("error_code") or "").strip(),
                "fallbackReason": str(event.get("fallback_reason") or "").strip(),
                "channelUuid": channel_uuid,
                "channelName": str(event.get("channel_name") or "").strip(),
                "messageId": message_id,
                "imageKey": image_key,
                "attempts": int(event.get("attempts") or 0),
                "accountName": str(event.get("account_name") or "").strip(),
            }
            items.append(item)
            if image_key:
                by_image[image_key] = item
    return items, by_image


def build_reason_summary(events):
    by_provider = Counter()
    by_stage = Counter()
    by_error_code = Counter()
    by_fallback = Counter()
    reason_pairs = Counter()
    by_channel = Counter()
    for event in events:
        by_provider[event["provider"] or "(none)"] += 1
        by_stage[event["stage"] or "(none)"] += 1
        by_error_code[event["errorCode"] or "(none)"] += 1
        by_fallback[event["fallbackReason"] or "(none)"] += 1
        reason_pairs[(event["provider"] or "(none)", event["errorCode"] or "(none)", event["fallbackReason"] or "(none)")] += 1
        channel_label = event["channelName"] or event["channelUuid"] or "(none)"
        by_channel[channel_label] += 1
    return {
        "totalFailureEvents": len(events),
        "uniqueFailedImages": len({e["imageKey"] for e in events if e["imageKey"]}),
        "byProvider": by_provider.most_common(),
        "byStage": by_stage.most_common(),
        "byErrorCode": by_error_code.most_common(),
        "byFallbackReason": by_fallback.most_common(),
        "topReasonPairs": [
            {"provider": provider, "errorCode": error_code, "fallbackReason": fallback_reason, "count": count}
            for (provider, error_code, fallback_reason), count in reason_pairs.most_common(20)
        ],
        "topChannels": [{"channel": channel, "count": count} for channel, count in by_channel.most_common(20)],
    }


def iter_channels():
    return sorted(set(list_ocr_retry_outbox_channels()) | set(list_ocr_failed_outbox_channels()))


def reset_message_state(channel_uuid, message_ids):
    path = message_state_path(channel_uuid)
    data = read_json(path, {})
    if not isinstance(data, dict):
        return 0
    updated = 0
    for msg_id in message_ids:
        current = data.get(msg_id)
        if not isinstance(current, dict):
            continue
        current["ocrAttempts"] = 0
        current["ocrStatus"] = "ocr_pending"
        updated += 1
    if updated:
        atomic_write_json(path, data)
    return updated


def reset_and_requeue(by_image):
    report_channels = []
    total_retry_before = 0
    total_failed_before = 0
    total_requeued_from_failed = 0
    total_retry_touched = 0
    total_state_reset = 0

    for channel_uuid in iter_channels():
        retry_entries = load_ocr_retry_outbox(channel_uuid)
        failed_entries = load_ocr_failed_outbox(channel_uuid)
        total_retry_before += len(retry_entries)
        total_failed_before += len(failed_entries)

        matched_retry = []
        matched_failed = []
        kept_failed = []
        touched_msg_ids = set()

        for entry in retry_entries:
            image_key = str(entry.get("imageKey") or "").strip()
            if image_key and image_key in by_image:
                new_entry = dict(entry)
                new_entry["attempts"] = 0
                matched_retry.append(new_entry)
                touched_msg_ids.add(str(new_entry.get("feishuMsgId") or "").strip())
            else:
                matched_retry.append(entry)

        for entry in failed_entries:
            image_key = str(entry.get("imageKey") or "").strip()
            if image_key and image_key in by_image:
                new_entry = dict(entry)
                new_entry["attempts"] = 0
                matched_failed.append(new_entry)
                touched_msg_ids.add(str(new_entry.get("feishuMsgId") or "").strip())
            else:
                kept_failed.append(entry)

        if not matched_failed and not touched_msg_ids:
            continue

        merged_retry = merge_ocr_retry_entries(matched_retry, matched_failed)
        save_ocr_retry_outbox(channel_uuid, merged_retry)
        save_ocr_failed_outbox(channel_uuid, kept_failed)

        state_reset = reset_message_state(channel_uuid, {m for m in touched_msg_ids if m})
        total_state_reset += state_reset
        total_retry_touched += sum(
            1 for entry in merged_retry
            if str(entry.get("imageKey") or "").strip() in by_image
        )
        total_requeued_from_failed += len(matched_failed)

        report_channels.append({
            "channelUuid": channel_uuid,
            "retryBefore": len(retry_entries),
            "failedBefore": len(failed_entries),
            "requeuedFromFailed": len(matched_failed),
            "retryEntriesTouched": sum(
                1 for entry in merged_retry
                if str(entry.get("imageKey") or "").strip() in by_image
            ),
            "failedRemaining": len(kept_failed),
            "messageStatesReset": state_reset,
        })

    return {
        "channelsTouched": len(report_channels),
        "retryBefore": total_retry_before,
        "failedBefore": total_failed_before,
        "requeuedFromFailed": total_requeued_from_failed,
        "retryEntriesTouched": total_retry_touched,
        "messageStatesReset": total_state_reset,
        "channels": report_channels,
    }


def main():
    events, by_image = load_today_failure_events()
    summary = build_reason_summary(events)
    requeue = reset_and_requeue(by_image)
    report = {
        "date": TARGET_DATE,
        "eventsPath": str(EVENTS_PATH),
        "summary": summary,
        "requeue": requeue,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
