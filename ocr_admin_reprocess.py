import json
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from state_store import (
    STATE_DIR,
    load_ocr_failed_outbox,
    load_ocr_retry_outbox,
    save_ocr_failed_outbox,
    save_ocr_retry_outbox,
)
from worker_ocr_outbox import enqueue_ocr_retry_entries


BASE_DIR = Path(__file__).parent.resolve()
LOG_DIR = BASE_DIR / "logs"
CONFIG_FILE = BASE_DIR / "sync_config.json"
SYNC_STATE_PATH = STATE_DIR / "ocr_failure_sync_state.json"
HOURLY_STATE_PATH = STATE_DIR / "ocr_admin_reprocess_hourly.json"
FAILURE_SYNC_STATUSES = {"error", "failed"}
FAILURE_SYNC_LOOKBACK_DAYS = int(os.environ.get("OCR_FAILURE_SYNC_LOOKBACK_DAYS", "3"))
FAILURE_SYNC_BATCH_SIZE = int(os.environ.get("OCR_FAILURE_SYNC_BATCH_SIZE", "200"))
REPROCESS_CLAIM_LIMIT = int(os.environ.get("OCR_REPROCESS_CLAIM_LIMIT", "30"))


def _read_json(path, fallback):
    try:
        if not path.exists():
            return fallback
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return fallback


def _write_json(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_cfg(config_file):
    with open(config_file, encoding="utf-8-sig") as f:
        return json.load(f)


def _default_base_url_resolver(cfg):
    ingest_url = str(cfg.get("msgflowweb_ingest_url") or "").strip()
    if "/api/" in ingest_url:
        return ingest_url.split("/api/", 1)[0].rstrip("/")
    parsed = urlparse(ingest_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return ""


def _auth_context(config_file, base_url_resolver):
    cfg = _load_cfg(config_file)
    resolver = base_url_resolver or _default_base_url_resolver
    base_url = resolver(cfg)
    token = str(cfg.get("msgflowweb_ingest_token") or os.environ.get("INGEST_SECRET") or "").strip()
    if not base_url or not token:
        return cfg, "", ""
    return cfg, base_url.rstrip("/"), token


def _iter_recent_event_files():
    if not LOG_DIR.exists():
        return []
    cutoff = time.time() - FAILURE_SYNC_LOOKBACK_DAYS * 86400
    files = []
    for path in LOG_DIR.glob("ocr_events_*.jsonl"):
        try:
            stat = path.stat()
        except Exception:
            continue
        if stat.st_mtime >= cutoff:
            files.append(path)
    return sorted(files)


def _load_sync_events():
    state = _read_json(SYNC_STATE_PATH, {})
    events = []
    next_state = {}

    for path in _iter_recent_event_files():
        key = str(path)
        try:
            size = path.stat().st_size
        except Exception:
            continue
        current = state.get(key) if isinstance(state.get(key), dict) else {}
        offset = int(current.get("offset") or 0)
        if offset < 0 or offset > size:
            offset = 0
        next_state[key] = {"offset": size}
        source_date = path.stem.rsplit("_", 1)[-1]

        with open(path, "rb") as handle:
            handle.seek(offset)
            while True:
                line = handle.readline()
                if not line:
                    break
                try:
                    event = json.loads(line.decode("utf-8", "replace"))
                except Exception:
                    continue
                status = str(event.get("status") or "").strip()
                if status not in FAILURE_SYNC_STATUSES:
                    continue
                image_key = str(event.get("image_key") or "").strip()
                if not image_key:
                    continue
                events.append({
                    "ts": event.get("ts"),
                    "channelName": event.get("channel_name"),
                    "channelUuid": event.get("channel_uuid"),
                    "messageId": event.get("message_id"),
                    "imageKey": image_key,
                    "stage": event.get("stage"),
                    "provider": event.get("provider"),
                    "status": status,
                    "errorCode": event.get("error_code"),
                    "fallbackReason": event.get("fallback_reason"),
                    "accountName": event.get("account_name"),
                    "imageHash": event.get("image_hash"),
                    "dimensions": event.get("dimensions"),
                    "imageSize": event.get("image_size"),
                    "attempts": event.get("attempts"),
                    "sourceDate": source_date,
                })
    return events, next_state


def sync_logged_ocr_failures(config_file=CONFIG_FILE, base_url_resolver=None):
    _cfg, base_url, token = _auth_context(config_file, base_url_resolver)
    if not base_url or not token:
        print("[admin-reocr] skip failure sync: msgflowweb base/token missing")
        return {"created": 0, "skipped": 0, "sent": 0}

    events, next_state = _load_sync_events()
    if not events:
        return {"created": 0, "skipped": 0, "sent": 0}

    created = 0
    skipped = 0
    session = requests.Session()
    for index in range(0, len(events), FAILURE_SYNC_BATCH_SIZE):
        batch = events[index:index + FAILURE_SYNC_BATCH_SIZE]
        resp = session.post(
            f"{base_url}/api/internal/ocr-failures/sync",
            headers={"Authorization": f"Bearer {token}"},
            json={"events": batch},
            timeout=(8, 60),
        )
        if resp.status_code != 200:
            raise RuntimeError(f"failure sync failed: HTTP {resp.status_code} {resp.text[:200]}")
        payload = resp.json()
        created += int(payload.get("created") or 0)
        skipped += int(payload.get("skipped") or 0)

    _write_json(SYNC_STATE_PATH, next_state)
    print(f"[admin-reocr] synced failure events sent={len(events)} created={created} skipped={skipped}")
    return {"created": created, "skipped": skipped, "sent": len(events)}


def claim_and_enqueue_admin_reprocess(config_file=CONFIG_FILE, base_url_resolver=None):
    _cfg, base_url, token = _auth_context(config_file, base_url_resolver)
    if not base_url or not token:
        print("[admin-reocr] skip claim: msgflowweb base/token missing")
        return {"claimed": 0, "queued": 0, "failed": 0}

    resp = requests.post(
        f"{base_url}/api/internal/ocr-failures/reprocess/claim",
        headers={"Authorization": f"Bearer {token}"},
        json={"limit": REPROCESS_CLAIM_LIMIT},
        timeout=(8, 30),
    )
    if resp.status_code != 200:
        raise RuntimeError(f"claim reprocess failed: HTTP {resp.status_code} {resp.text[:200]}")

    requests_to_run = resp.json().get("requests", [])
    if not isinstance(requests_to_run, list) or not requests_to_run:
        return {"claimed": 0, "queued": 0, "failed": 0}

    queued = 0
    failed = 0
    for request_item in requests_to_run:
        request_id = str(request_item.get("id") or "").strip()
        channel_id = str(request_item.get("channelId") or "").strip()
        feishu_msg_id = str(request_item.get("feishuMsgId") or "").strip()
        root_image_key = str(request_item.get("rootImageKey") or "").strip()
        failed_image_key = str(request_item.get("failedImageKey") or "").strip()
        message_created_at = str(request_item.get("messageCreatedAt") or "").strip()
        if not request_id or not channel_id or not feishu_msg_id or not root_image_key:
            report_admin_reprocess_result(
                request_id,
                "failed",
                "missing channelId / feishuMsgId / rootImageKey for admin reprocess request",
                config_file=config_file,
                base_url_resolver=base_url_resolver,
            )
            failed += 1
            continue

        entry = {
            "feishuMsgId": feishu_msg_id,
            "messageId": feishu_msg_id,
            "imageKey": root_image_key,
            "content": f"[admin-reocr] {failed_image_key or root_image_key}",
            "createdAt": message_created_at,
            "attempts": 0,
            "adminReprocessRequestId": request_id,
            "adminFailedImageKey": failed_image_key or root_image_key,
            "adminSegmentKey": request_item.get("segmentKey"),
        }
        failed_outbox = load_ocr_failed_outbox(channel_id)
        trimmed_failed_outbox = [
            item for item in failed_outbox
            if not isinstance(item, dict) or str(item.get("imageKey") or "") != root_image_key
        ]
        if len(trimmed_failed_outbox) != len(failed_outbox):
            save_ocr_failed_outbox(channel_id, trimmed_failed_outbox)
        result = enqueue_ocr_retry_entries(
            channel_id,
            [entry],
            load_ocr_retry_outbox,
            save_ocr_retry_outbox,
        )
        if result.get("added"):
            queued += 1
        else:
            queued += 1
        print(
            f"[admin-reocr] queued request={request_id} channel={channel_id} "
            f"image={root_image_key} failed_image={failed_image_key or root_image_key}"
        )

    return {"claimed": len(requests_to_run), "queued": queued, "failed": failed}


def report_admin_reprocess_result(
    request_id,
    status,
    error_message=None,
    *,
    config_file=CONFIG_FILE,
    base_url_resolver=None,
):
    if not request_id or status not in {"success", "failed", "cancelled"}:
        return False
    _cfg, base_url, token = _auth_context(config_file, base_url_resolver)
    if not base_url or not token:
        print("[admin-reocr] skip report: msgflowweb base/token missing")
        return False
    resp = requests.post(
        f"{base_url}/api/internal/ocr-failures/reprocess/report",
        headers={"Authorization": f"Bearer {token}"},
        json={
          "requestId": request_id,
          "status": status,
          "errorMessage": str(error_message or "")[:1000],
        },
        timeout=(8, 30),
    )
    if resp.status_code != 200:
        print(
            f"[admin-reocr] report failed request={request_id} "
            f"status={status} http={resp.status_code} body={resp.text[:160]}"
        )
        return False
    return True


def report_admin_reprocess_entries(
    entries,
    status,
    error_message=None,
    *,
    config_file=CONFIG_FILE,
    base_url_resolver=None,
):
    seen = set()
    reported = 0
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        request_id = str(entry.get("adminReprocessRequestId") or "").strip()
        if not request_id or request_id in seen:
            continue
        seen.add(request_id)
        if report_admin_reprocess_result(
            request_id,
            status,
            error_message,
            config_file=config_file,
            base_url_resolver=base_url_resolver,
        ):
            reported += 1
    if reported:
        print(f"[admin-reocr] reported {reported} request(s) status={status}")
    return reported


def run_hourly_admin_ocr_housekeeping(config_file=CONFIG_FILE, base_url_resolver=None):
    hour_key = time.strftime("%Y%m%d%H")
    state = _read_json(HOURLY_STATE_PATH, {})
    if state.get("hourKey") == hour_key:
        return {"skipped": True}

    sync_result = sync_logged_ocr_failures(config_file=config_file, base_url_resolver=base_url_resolver)
    queue_result = claim_and_enqueue_admin_reprocess(config_file=config_file, base_url_resolver=base_url_resolver)
    _write_json(HOURLY_STATE_PATH, {"hourKey": hour_key, "ranAt": time.strftime("%Y-%m-%d %H:%M:%S")})
    return {
        "skipped": False,
        "sync": sync_result,
        "queue": queue_result,
    }
