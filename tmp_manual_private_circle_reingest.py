import base64
import json
from pathlib import Path

import requests

from ingest_client import ingest_to_msgflowweb
from msgflow_worker import ocr_images_batch
from ocr_retry_pipeline import process_ocr_retry_results
from state_store import update_message_state


BASE_DIR = Path(__file__).parent.resolve()
CFG = json.loads((BASE_DIR / "sync_config.json").read_text(encoding="utf-8-sig"))
FILTERS = CFG.get("global_filters") or {}
CHANNEL_UUID = "81e8687a-b2f2-4dca-a724-67abaf5e9243"
CHAT_ID = "oc_a4c7bfce4e5a4fd73894209487f63307"
ENTRY = {
    "feishuMsgId": "om_x100b688775fc1cacde716311bee72c4",
    "messageId": "om_x100b688775fc1cacde716311bee72c4",
    "imageKey": "img_v3_0214f_7ba6a261-d9bc-4d6f-a565-753aaad9b1dg",
    "content": "[Image: img_v3_0214f_7ba6a261-d9bc-4d6f-a565-753aaad9b1dg]",
    "createdAt": "2026-08-11T22:38:06.520956",
    "attempts": 0,
    "manualPath": r"C:\Users\Administrator\Pictures\Saved Pictures\20260812-190345.jpg",
}


def main():
    image_path = Path(ENTRY["manualPath"])
    raw = image_path.read_bytes()
    image_key = ENTRY["imageKey"]
    key_to_b64 = {image_key: base64.b64encode(raw).decode("ascii")}
    ctx_by_key = {
        image_key: {
            "channel_name": "私募机构圈",
            "channel_uuid": CHANNEL_UUID,
            "chat_id": CHAT_ID,
            "message_id": ENTRY["messageId"],
            "attempts": int(ENTRY.get("attempts") or 0),
            "image_key": image_key,
        }
    }
    print(f"[manual-reingest] loaded {image_key} bytes={len(raw)} from {image_path}")

    ocr_results = ocr_images_batch(key_to_b64, FILTERS, ctx_by_key=ctx_by_key)
    print("[manual-reingest] ocr results keys:", sorted(ocr_results.keys()))

    import ocr_engine as ocr_engine_mod

    decision = process_ocr_retry_results(
        [ENTRY],
        ocr_results,
        FILTERS,
        no_text_marker=getattr(ocr_engine_mod, "NO_TEXT", None),
    )

    success_ids = [msg.get("feishuMsgId") for msg in decision["successful_messages"]]
    pending_ids = [entry.get("feishuMsgId") for entry in decision["still_pending"]]
    filtered_ids = [entry.get("feishuMsgId") for entry in decision["filtered_entries"]]
    no_text_ids = [entry.get("feishuMsgId") for entry in decision["no_text_entries"]]
    exhausted_ids = [entry.get("feishuMsgId") for entry in decision.get("exhausted_entries") or []]

    print(f"[manual-reingest] successful={success_ids}")
    print(f"[manual-reingest] still_pending={pending_ids}")
    print(f"[manual-reingest] filtered={filtered_ids}")
    print(f"[manual-reingest] no_text={no_text_ids}")
    print(f"[manual-reingest] exhausted={exhausted_ids}")

    if not decision["successful_messages"]:
        raise SystemExit("[manual-reingest] no successful OCR messages to ingest")

    ok = ingest_to_msgflowweb(requests.Session(), CHANNEL_UUID, decision["successful_messages"], CFG)
    if not ok:
        raise SystemExit("[manual-reingest] ingest_to_msgflowweb failed")

    for msg in decision["successful_messages"]:
        msg_id = msg.get("feishuMsgId")
        update_message_state(
            CHANNEL_UUID,
            msg_id,
            ocrStatus="ocr_success",
            ocrAttempts=0,
            ingested=True,
            ocrFinalRecovered=True,
            ocrFinalDiscarded=False,
            ocrManualImported=True,
        )
    for entry in decision["filtered_entries"]:
        update_message_state(
            CHANNEL_UUID,
            entry.get("feishuMsgId"),
            ocrStatus="ocr_empty",
            ocrAttempts=0,
            ocrFinalDiscarded=True,
        )
    for entry in decision["no_text_entries"]:
        update_message_state(
            CHANNEL_UUID,
            entry.get("feishuMsgId"),
            ocrStatus="ocr_empty",
            ocrAttempts=0,
            ocrFinalDiscarded=True,
        )
    for entry in decision["still_pending"]:
        update_message_state(
            CHANNEL_UUID,
            entry.get("feishuMsgId"),
            ocrStatus="ocr_failed",
            ocrAttempts=entry.get("attempts"),
            ocrFinalDiscarded=False,
        )
    for entry in decision.get("exhausted_entries") or []:
        update_message_state(
            CHANNEL_UUID,
            entry.get("feishuMsgId"),
            ocrStatus="ocr_failed",
            ocrAttempts=entry.get("attempts"),
            ocrFinalDiscarded=True,
        )

    print("[manual-reingest] done")


if __name__ == "__main__":
    main()
