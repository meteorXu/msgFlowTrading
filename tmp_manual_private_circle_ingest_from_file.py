import base64
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import requests

from ingest_client import ingest_to_msgflowweb
from ingest_contract import build_ingest_message
from msgflow_worker import ocr_images_batch
from ocr_image_pipeline import image_ingest_entry
from ocr_retry_pipeline import process_ocr_retry_results
from state_store import update_message_state


BASE_DIR = Path(__file__).parent.resolve()
CFG = json.loads((BASE_DIR / "sync_config.json").read_text(encoding="utf-8-sig"))
FILTERS = CFG.get("global_filters") or {}
CHANNEL_NAME = "私募机构圈"
CHANNEL_UUID = "81e8687a-b2f2-4dca-a724-67abaf5e9243"
CHAT_ID = "oc_a4c7bfce4e5a4fd73894209487f63307"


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


def infer_created_at_from_filename(path: Path) -> tuple[str, str, str]:
    match = re.search(r"(\d{14})", path.name)
    if match:
        stamp = match.group(1)
        local_dt = dt.datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(
            tzinfo=dt.timezone(dt.timedelta(hours=8))
        )
    else:
        stat_dt = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone(dt.timedelta(hours=8)))
        local_dt = stat_dt
        stamp = local_dt.strftime("%Y%m%d%H%M%S")
    utc_dt = local_dt.astimezone(dt.timezone.utc)
    return stamp, utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), local_dt.strftime("%Y-%m-%d %H:%M:%S")


def build_ids(path: Path) -> tuple[str, str, str, str]:
    raw = path.read_bytes()
    sha16 = hashlib.sha256(raw).hexdigest()[:16]
    stamp, created_at_utc, created_at_local = infer_created_at_from_filename(path)
    feishu_msg_id = f"manual_{CHANNEL_UUID}_{stamp}_{sha16}"
    image_key = f"manual_img_{stamp}_{sha16}"
    return feishu_msg_id, image_key, created_at_utc, created_at_local


def finalize_from_progress(path: Path, root_image_key: str):
    progress_path = BASE_DIR / "tmp_state" / f"long_split_progress_{root_image_key}.json"
    if not progress_path.exists():
        return None, 0

    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    segments = progress.get("segments") or []
    segments_by_index = {
        seg.get("index"): seg
        for seg in segments
        if isinstance(seg, dict) and seg.get("index") and seg.get("text")
    }
    total_segments = int(progress.get("total_segments") or 0)
    if not segments_by_index:
        return None, 0

    import ocr_engine as ocr_engine_mod

    if total_segments and len(segments_by_index) < total_segments:
        seg_list = ocr_engine_mod._iter_long_image_segments(base64.b64encode(path.read_bytes()).decode("ascii"))
        for idx in range(1, min(total_segments, len(seg_list)) + 1):
            idx_tag = f"seg{idx}"
            if idx_tag in segments_by_index:
                continue
            seg_b64, box, _meta = seg_list[idx - 1]
            repair_key = f"{root_image_key}#{idx_tag}_repair"
            ctx_by_key = {
                repair_key: {
                    "channel_name": CHANNEL_NAME,
                    "channel_uuid": CHANNEL_UUID,
                    "chat_id": CHAT_ID,
                    "message_id": f"{root_image_key}#{idx_tag}",
                    "attempts": 0,
                    "image_key": repair_key,
                }
            }
            repair_results = ocr_images_batch({repair_key: seg_b64}, FILTERS, ctx_by_key=ctx_by_key)
            repair_text = repair_results.get(repair_key)
            if isinstance(repair_text, str) and repair_text and repair_text != getattr(ocr_engine_mod, "NO_TEXT", None):
                cleaned = ocr_engine_mod._clean_ocr_text(repair_text)
                if cleaned:
                    segments_by_index[idx_tag] = {
                        "index": idx_tag,
                        "box": list(box),
                        "text": cleaned,
                    }

    ordered_texts = [
        segments_by_index[f"seg{i}"]["text"]
        for i in range(1, total_segments + 1)
        if f"seg{i}" in segments_by_index and segments_by_index[f"seg{i}"].get("text")
    ]
    if not ordered_texts:
        return None, len(segments_by_index)
    merged = ocr_engine_mod._merge_segment_texts(ordered_texts).strip()
    return merged or None, len(ordered_texts)


def ingest_manual_file(path: Path) -> None:
    if not path.exists():
        raise SystemExit(f"missing file: {path}")

    raw = path.read_bytes()
    feishu_msg_id, image_key, created_at_utc, created_at_local = build_ids(path)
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
            "long_split_no_cache": True,
        }
    }

    print(
        f"[manual-ingest] file={path} msg={feishu_msg_id} "
        f"image={image_key} bytes={len(raw)} created_local={created_at_local}"
    )

    ocr_results = ocr_images_batch(key_to_b64, FILTERS, ctx_by_key=ctx_by_key)
    import ocr_engine as ocr_engine_mod
    decision = process_ocr_retry_results(
        [entry],
        ocr_results,
        FILTERS,
        no_text_marker=getattr(ocr_engine_mod, "NO_TEXT", None),
    )

    success_messages = decision["successful_messages"]
    segment_count = 1
    if not success_messages:
        merged, segment_count = finalize_from_progress(path, image_key)
        if not merged:
            raise SystemExit("[manual-ingest] OCR did not produce ingestable text")
        success_messages = [
            build_ingest_message(
                feishu_msg_id,
                "",
                created_at_utc,
                images=[image_ingest_entry(image_key, merged)],
            )
        ]

    ok = ingest_to_msgflowweb(requests.Session(), CHANNEL_UUID, success_messages, CFG)
    if not ok:
        raise SystemExit("[manual-ingest] ingest_to_msgflowweb failed")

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
        manualImagePath=str(path),
        manualImageKey=image_key,
        manualChannelName=CHANNEL_NAME,
        manualSegmentCount=segment_count,
    )
    print(f"[manual-ingest] done feishuMsgId={feishu_msg_id}")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python tmp_manual_private_circle_ingest_from_file.py <image_path>")
    load_env_file(BASE_DIR / ".env.local")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    ingest_manual_file(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
