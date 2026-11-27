import json
import os
import time

import requests

from channel_config_sync import config_file_lock
from state_store import ocr_retry_outbox_path


OCR_ORPHAN_FETCH_LIMIT = 20000


def reconcile_ocr_orphans(config_file, base_url_resolver):
    """日切对账:修复 DB=pending+空 但不在任何本地 outbox 的 OCR 孤儿图。"""
    from msgflow_worker import _enqueue_ocr_retry_entries
    from state_store import load_ocr_failed_outbox, load_ocr_retry_outbox

    recover_days = int(os.environ.get("OCR_ORPHAN_RECOVER_DAYS") or 14)
    with open(config_file, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    base_url = base_url_resolver(cfg)
    token = str(cfg.get("msgflowweb_ingest_token") or os.environ.get("INGEST_SECRET") or "").strip()
    if not base_url or not token:
        print("[reconcile] skip: msgflowweb base/token missing")
        return

    try:
        resp = requests.get(
            f"{base_url}/api/internal/ocr-orphans",
            headers={"Authorization": f"Bearer {token}"},
            params={"limit": OCR_ORPHAN_FETCH_LIMIT},
            timeout=(8, 30),
        )
        if resp.status_code != 200:
            print(f"[reconcile] fetch orphans failed: HTTP {resp.status_code} {resp.text[:120]}")
            return
        orphans = resp.json().get("orphans", [])
    except Exception as exc:
        print(f"[reconcile] fetch orphans failed: {exc}")
        return

    if not orphans:
        print("[reconcile] no pending orphans")
        return

    name2uuid = {
        t.get("group_name"): t.get("channelUuid")
        for t in cfg.get("tasks", []) if t.get("group_name") and t.get("channelUuid")
    }
    id2uuid = {
        t.get("channelUuid"): t.get("channelUuid")
        for t in cfg.get("tasks", []) if t.get("channelUuid")
    }
    cutoff_date = time.strftime("%Y-%m-%d", time.gmtime(time.time() - recover_days * 86400))

    by_uuid = {}
    outbox_seen = {}
    expired_keys = []
    no_uuid = 0

    for orphan in orphans:
        image_key = orphan.get("imageKey")
        message_id = orphan.get("feishuMsgId")
        channel_name = orphan.get("channelName")
        created = str(orphan.get("createdAt") or "")
        channel_id = str(orphan.get("channelId") or "")
        if not image_key or not message_id:
            continue
        created_date = created[:10]
        if not created_date or created_date < cutoff_date:
            expired_keys.append(image_key)
            continue
        channel_uuid = id2uuid.get(channel_id) or name2uuid.get(channel_name)
        if not channel_uuid:
            no_uuid += 1
            continue
        if channel_uuid not in outbox_seen:
            # 已经进了低频重试层(failed outbox)的图不再拉回主队列 ——
            # 它们的 attempts 已经用完,拉回来只是让同一张图无限重试。
            outbox_seen[channel_uuid] = {
                e.get("imageKey") for e in load_ocr_retry_outbox(channel_uuid) if isinstance(e, dict)
            } | {
                e.get("imageKey") for e in load_ocr_failed_outbox(channel_uuid) if isinstance(e, dict)
            }
        if image_key in outbox_seen[channel_uuid]:
            continue
        by_uuid.setdefault(channel_uuid, []).append({
            "feishuMsgId": message_id,
            "messageId": message_id,
            "imageKey": image_key,
            "content": str(orphan.get("content") or "")[:200],
            "createdAt": created,
            "attempts": 0,
        })
        outbox_seen[channel_uuid].add(image_key)

    enq_total = 0
    for channel_uuid, entries in by_uuid.items():
        # 消费者正在同时改这些 outbox 文件 —— 加锁，避免对账用旧快照把
        # 刚处理掉的条目又写回去（那会让同一张图重复识别一遍，白花钱）。
        try:
            with config_file_lock(ocr_retry_outbox_path(channel_uuid)):
                _enqueue_ocr_retry_entries(channel_uuid, entries)
        except Exception as exc:
            print(f"[reconcile] enqueue failed channel={channel_uuid}: {exc}")
            continue
        enq_total += len(entries)

    failed_total = 0
    if expired_keys:
        try:
            response = requests.post(
                f"{base_url}/api/internal/ocr-orphans",
                headers={"Authorization": f"Bearer {token}"},
                json={"imageKeys": expired_keys},
                timeout=(8, 30),
            )
            if response.status_code == 200:
                failed_total = response.json().get("updated", 0)
            else:
                print(f"[reconcile] mark-failed failed: HTTP {response.status_code} {response.text[:120]}")
        except Exception as exc:
            print(f"[reconcile] mark-failed failed: {exc}")

    print(
        f"[reconcile] orphans={len(orphans)} re-enqueued={enq_total} "
        f"marked_failed={failed_total} no_uuid_skip={no_uuid} recover_days={recover_days}"
    )
