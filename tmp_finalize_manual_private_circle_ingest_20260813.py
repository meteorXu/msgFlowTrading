import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path

import requests

from ingest_client import ingest_to_msgflowweb
from ingest_contract import build_ingest_message
from msgflow_worker import ocr_images_batch
from ocr_image_pipeline import image_ingest_entry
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
    stamp = path.stem.split("_", 1)[0]
    local_dt = dt.datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(
        tzinfo=dt.timezone(dt.timedelta(hours=8))
    )
    utc_dt = local_dt.astimezone(dt.timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), local_dt.strftime("%Y-%m-%d %H:%M:%S")


def main():
    load_env_file(BASE_DIR / ".env.local")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    if not MANUAL_PATH.exists():
        raise SystemExit(f"missing manual file: {MANUAL_PATH}")

    raw = MANUAL_PATH.read_bytes()
    sha16 = hashlib.sha256(raw).hexdigest()[:16]
    created_at_utc, created_at_local = infer_created_at_from_filename(MANUAL_PATH)
    feishu_msg_id = f"manual_{CHANNEL_UUID}_20260813_194634_{sha16}"
    root_image_key = f"manual_img_20260813_194634_{sha16}"
    progress_path = BASE_DIR / "tmp_state" / f"long_split_progress_{root_image_key}.json"
    if not progress_path.exists():
        raise SystemExit(f"missing progress file: {progress_path}")

    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    segments = progress.get("segments") or []
    segments_by_index = {seg.get("index"): seg for seg in segments if isinstance(seg, dict) and seg.get("index")}
    print(f"[manual-finalize] existing segments={len(segments_by_index)} total={progress.get('total_segments')}")

    import ocr_engine as ocr_engine_mod

    if "seg14" not in segments_by_index:
        seg_list = ocr_engine_mod._iter_long_image_segments(base64.b64encode(raw).decode("ascii"))
        if len(seg_list) >= 14:
            seg_b64, box, _meta = seg_list[13]
            repair_key = f"{root_image_key}#seg14_repair"
            ctx_by_key = {
                repair_key: {
                    "channel_name": CHANNEL_NAME,
                    "channel_uuid": CHANNEL_UUID,
                    "chat_id": CHAT_ID,
                    "message_id": f"{root_image_key}#seg14",
                    "attempts": 0,
                    "image_key": repair_key,
                }
            }
            repair_results = ocr_images_batch({repair_key: seg_b64}, FILTERS, ctx_by_key=ctx_by_key)
            repair_text = repair_results.get(repair_key)
            if isinstance(repair_text, str) and repair_text and repair_text != getattr(ocr_engine_mod, "NO_TEXT", None):
                cleaned = ocr_engine_mod._clean_ocr_text(repair_text)
                if cleaned:
                    segments_by_index["seg14"] = {
                        "index": "seg14",
                        "box": list(box),
                        "text": cleaned,
                    }
                    print(f"[manual-finalize] repaired seg14 chars={len(cleaned)}")
        else:
            print("[manual-finalize] unexpected segment count when rebuilding seg14")

    ordered_texts = [
        segments_by_index[f"seg{i}"]["text"]
        for i in range(1, 15)
        if f"seg{i}" in segments_by_index and segments_by_index[f"seg{i}"].get("text")
    ]
    if not ordered_texts:
        raise SystemExit("[manual-finalize] no OCR text available")

    merged = ocr_engine_mod._merge_segment_texts(ordered_texts).strip()
    if not merged:
        raise SystemExit("[manual-finalize] merged OCR text empty")

    message = build_ingest_message(
        feishu_msg_id,
        "",
        created_at_utc,
        images=[image_ingest_entry(root_image_key, merged)],
    )
    ok = ingest_to_msgflowweb(requests.Session(), CHANNEL_UUID, [message], CFG)
    if not ok:
        raise SystemExit("[manual-finalize] ingest_to_msgflowweb failed")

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
        manualImageKey=root_image_key,
        manualChannelName=CHANNEL_NAME,
        manualSegmentCount=len(ordered_texts),
    )
    print(f"[manual-finalize] merged_chars={len(merged)}")
    print(f"[manual-finalize] done feishuMsgId={feishu_msg_id}")


if __name__ == "__main__":
    main()
