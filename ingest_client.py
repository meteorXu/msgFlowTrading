#!/usr/bin/env python3
"""Msgflow web ingest helpers and outbox flush utilities."""

import json
from urllib.parse import urlsplit, urlunsplit

from ingest_contract import build_ingest_request
from state_store import update_message_state


TERMINAL_OCR_STATUSES = {"failed", "resource_deleted", "resource_permission_failed"}


def sync_terminal_ocr_statuses(http_session, entries, cfg):
    """Batch-sync terminal image states without downgrading successful OCR rows."""
    cfg = cfg or {}
    ingest_url = str(cfg.get("msgflowweb_ingest_url") or "").strip()
    token = str(cfg.get("msgflowweb_ingest_token") or "").strip()
    if not ingest_url or not token:
        print("[OCR][terminal] status sync skipped: msgflowweb URL/token missing")
        return False

    parsed = urlsplit(ingest_url)
    api_marker = "/api/"
    if api_marker in parsed.path:
        base_path = parsed.path.split(api_marker, 1)[0]
    else:
        base_path = parsed.path.rstrip("/")
    endpoint = urlunsplit((parsed.scheme, parsed.netloc, f"{base_path}/api/internal/ocr-orphans", "", ""))

    unique_entries = {}
    for entry in entries or []:
        msg_id = str(entry.get("feishuMsgId") or entry.get("messageId") or "").strip()
        image_key = str(entry.get("imageKey") or "").strip()
        status = str(entry.get("terminalReason") or "").strip()
        if not msg_id or not image_key or status not in TERMINAL_OCR_STATUSES:
            continue
        unique_entries[(msg_id, image_key, status)] = {
            "feishuMsgId": msg_id,
            "imageKey": image_key,
            "status": status,
        }

    if not unique_entries:
        return True

    try:
        response = http_session.post(
            endpoint,
            json={"entries": list(unique_entries.values())},
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=(8, 30),
        )
        if response.status_code != 200:
            print(f"[OCR][terminal] status sync failed: HTTP {response.status_code} {response.text[:120]}")
            return False
        updated = response.json().get("updated", 0)
        print(f"[OCR][terminal] status sync entries={len(unique_entries)} updated={updated}")
        return True
    except Exception as exc:
        print(f"[OCR][terminal] status sync failed: {exc}")
        return False


def ingest_to_msgflowweb(http_session, channel_uuid, messages, cfg):
    """POST messages to msgflowweb /api/ingest."""
    cfg = cfg or {}
    url = cfg.get("msgflowweb_ingest_url")
    token = cfg.get("msgflowweb_ingest_token")
    if not url or not token:
        print("[INGEST][ERROR] msgflowweb_ingest_url/token not configured; keeping messages queued")
        return False
    link_payload_count = 0
    for msg in messages:
        links = msg.get("links")
        if not links:
            continue
        try:
            parsed = json.loads(links) if isinstance(links, str) else links
            link_payload_count += len(parsed) if isinstance(parsed, list) else 1
        except Exception:
            link_payload_count += 1
    print(f"[INGEST] posting channel={channel_uuid} messages={len(messages)} links={link_payload_count}")
    try:
        resp = http_session.post(url, json=build_ingest_request(channel_uuid, messages), headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            created_ids = [str(x) for x in data.get("createdMessageIds", [])]
            skipped_ids = [str(x) for x in data.get("skippedMessageIds", [])]
            updated = int(data.get("updatedImageCount", 0)) + int(data.get("updatedMessageCount", 0))
            print(
                f"[INGEST] -> msgflowweb {data.get('newCount', 0)} new, "
                f"{data.get('skipCount', 0)} skip, "
                f"{data.get('updatedImageCount', 0)} ocr_image_update, "
                f"{data.get('updatedMessageCount', 0)} message_update"
            )
            for msg_id in created_ids:
                print(f"[INGEST_NEW] channel={channel_uuid} feishuMsgId={msg_id}")
                update_message_state(channel_uuid, msg_id, ingested=True, ingestResult="created")
            for msg_id in skipped_ids:
                print(f"[INGEST_SKIP] channel={channel_uuid} feishuMsgId={msg_id} reason=duplicate_feishuMsgId")
                update_message_state(channel_uuid, msg_id, ingestSkipped=True, ingestSkipReason="duplicate_feishuMsgId")
            if updated:
                print(f"[INGEST_UPDATE] channel={channel_uuid} updates={updated}")
            return True
        print(f"[INGEST] msgflowweb error {resp.status_code}: {resp.text[:100]}")
    except Exception as e:
        print(f"[INGEST] failed: {e}")
    return False


def flush_ingest_queue(http_session, channel_uuid, ingest_queue, cfg):
    if not channel_uuid or not ingest_queue:
        return True
    pending = list(ingest_queue)
    ok = ingest_to_msgflowweb(http_session, channel_uuid, pending, cfg)
    if ok:
        for msg in pending:
            msg_id = msg.get("feishuMsgId")
            if msg_id:
                update_message_state(channel_uuid, msg_id, ingestRequestCompleted=True)
        del ingest_queue[:len(pending)]
    else:
        print(f"[INGEST] keeping {len(ingest_queue)} queued message(s) for final retry")
    return ok
