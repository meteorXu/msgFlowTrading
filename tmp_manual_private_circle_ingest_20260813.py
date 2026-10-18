import base64
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

import requests

from ingest_client import ingest_to_msgflowweb
from msgflow_worker import ocr_images_batch
from ocr_retry_pipeline import process_ocr_retry_results
from state_store import update_message_state


BASE_DIR = Path(__file__).parent.resolve()
CFG = json.loads((BASE_DIR / "sync_config.json").read_text(encoding="utf-8-sig"))
FILTERS = CFG.get("global_filters") or {}
CHANNEL_NAME = "私募机构圈"
CHANNEL_UUID = "81e8687a-b2f2-4dca-a724-67abaf5e9243"
CHAT_ID = "oc_a4c7bfce4e5a4fd73894209487f63307"
MANUAL_PATH = Path(r"C:\Users\Administrator\Pictures\Saved Pictures\20260813194634_243_169.png")


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def infer_created_at_from_filename(path: Path) -> tuple[str, str]:
    match = re.search(r"(\d{14})", path.name)
    if match:
        local_dt = dt.datetime.strptime(match.group(1), "%Y%m%d%H%M%S").replace(
            tzinfo=dt.timezone(dt.timedelta(hours=8))
        )
    else:
        stat_dt = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone(dt.timedelta(hours=8)))
        local_dt = stat_dt
    utc_dt = local_dt.astimezone(dt.timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), local_dt.strftime("%Y-%m-%d %H:%M:%S")


def main():
    load_env_file(BASE_DIR / ".env.local")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    if not MANUAL_PATH.exists():
        raise SystemExit(f"[manual-ingest] missing file: {MANUAL_PATH}")

    raw = MANUAL_PATH.read_bytes()
    sha16 = hashlib.sha256(raw).hexdigest()[:16]
    created_at_utc, created_at_local = infer_created_at_from_filename(MANUAL_PATH)
    feishu_msg_id = f"manual_{CHANNEL_UUID}_20260813_194634_{sha16}"
    image_key = f"manual_img_20260813_194634_{sha16}"
    entry = {
        "feishuMsgId": feishu_msg_id,
        "messageId": feishu_msg_id,
        "imageKey": image_key,
        "content": "",
        "createdAt": created_at_utc,
        "attempts": 0,
    }
    key_to_b64 = {image_key: base64.b64encode(raw).decode("ascii")}
    ctx_by_key = {
        image_key: {
            "channel_name": CHANNEL_NAME,
            "channel_uuid": CHANNEL_UUID,
            "chat_id": CHAT_ID,
            "message_id": feishu_msg_id,
            "attempts": 0,
            "image_key": image_key,
        }
    }

    print(
        f"[manual-ingest] channel={CHANNEL_NAME} msg={feishu_msg_id} "
        f"image={image_key} bytes={len(raw)} created_local={created_at_local}"
    )

    ocr_results = ocr_images_batch(key_to_b64, FILTERS, ctx_by_key=ctx_by_key)
    print("[manual-ingest] ocr result keys:", sorted(ocr_results.keys()))

    import ocr_engine as ocr_engine_mod

    decision = process_ocr_retry_results(
        [entry],
        ocr_results,
        FILTERS,
        no_text_marker=getattr(ocr_engine_mod, "NO_TEXT", None),
    )

    success_messages = decision["successful_messages"]
    print("[manual-ingest] success_count=", len(success_messages))
    print("[manual-ingest] pending_count=", len(decision["still_pending"]))
    print("[manual-ingest] filtered_count=", len(decision["filtered_entries"]))
    print("[manual-ingest] no_text_count=", len(decision["no_text_entries"]))
    print("[manual-ingest] exhausted_count=", len(decision.get("exhausted_entries") or []))

    if not success_messages:
        raise SystemExit("[manual-ingest] no successful OCR message to ingest")

    ok = ingest_to_msgflowweb(requests.Session(), CHANNEL_UUID, success_messages, CFG)
    if not ok:
        raise SystemExit("[manual-ingest] ingest_to_msgflowweb failed")

    ocr_preview = ""
    if success_messages and success_messages[0].get("images"):
        ocr_preview = str(success_messages[0]["images"][0].get("ocrText") or "")[:240]

    update_message_state(
        CHANNEL_UUID,
        feishu_msg_id,
        fetched=True,
        fetchedAt=created_at_local,
        ocrStatus="ocr_success",
        ocrAttempts=0,
        ingested=True,
        ocrFinalRecovered=True,
        ocrFinalDiscarded=False,
        ocrManualImported=True,
        manualImagePath=str(MANUAL_PATH),
        manualImageKey=image_key,
        manualChannelName=CHANNEL_NAME,
    )
    print(f"[manual-ingest] done feishuMsgId={feishu_msg_id}")
    print(f"[manual-ingest] ocr_preview={ocr_preview}")


if __name__ == "__main__":
    main()
