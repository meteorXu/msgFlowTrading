#!/usr/bin/env python3
"""
Standalone watermark-preview generator.

Purpose:
- Keep OCR runtime untouched.
- Download original Feishu image bytes without OCR compression.
- Detect promotional watermark candidates anywhere in the image.
- Probe candidate crops with a lightweight OCR call.
- Remove confirmed watermark regions and write preview images.
- Preserve output format with the same extension as the original image bytes.
"""

from __future__ import annotations
import os
import sys

IS_WINDOWS = sys.platform == "win32"

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import requests

from lark_client import BASE_DIR, build_env, run_lark
from image_meta import image_dims_from_bytes
import wm_remove

try:
    import wm_text_locate as _wm_locate
except Exception:
    _wm_locate = None

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TZ = timezone(timedelta(hours=8))
IMG_RE = re.compile(r"img_v3_[A-Za-z0-9_\-]+")

DEFAULT_WATERMARK_KEYWORDS = (
    "加小植物微信",
    "大小植物微信",
    "小植物微信",
    "植物微信",
    "小植物",
    "小植",
    "植物",
    "防断更",
    "prp7878",
    "prp78",
    "id:100079",
    "100079",
    "id:100189",
    "100189",
    "红色水印",
)

_ENV_FILE_NAMES = (".env.local", ".env")


def _parse_env_line(line: str):
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    if stripped.startswith("export "):
        stripped = stripped[len("export "):].lstrip()
    key, value = stripped.split("=", 1)
    key = key.strip()
    value = value.strip()
    if not key:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return key, value


def load_env_files():
    for root in (BASE_DIR, BASE_DIR.parent / "msgFlowWeb"):
        for name in _ENV_FILE_NAMES:
            path = root / name
            if not path.exists():
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        parsed = _parse_env_line(line)
                        if not parsed:
                            continue
                        key, value = parsed
                        if value and key not in os.environ:
                            os.environ[key] = value
            except Exception:
                continue


def load_watermark_keywords() -> List[str]:
    keywords = list(DEFAULT_WATERMARK_KEYWORDS)
    cfg_path = BASE_DIR / "sync_config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        blocks = []
        if isinstance(cfg, dict):
            for block_key in ("filters", "global_filters"):
                block = cfg.get(block_key)
                if isinstance(block, dict):
                    blocks.append(block)
        for block in blocks:
            for key in ("watermark_keywords", "keywords"):
                values = block.get(key)
                if isinstance(values, list):
                    keywords.extend(str(v) for v in values if v)
    except Exception:
        pass
    seen = set()
    out = []
    for kw in keywords:
        nk = wm_remove.normalize_keyword_text(kw)
        if nk and nk not in seen:
            seen.add(nk)
            out.append(str(kw))
    return out


def _longest_common_digit_run(a: str, b: str) -> int:
    if not a or not b:
        return 0
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            run = 0
            while i + run < len(a) and j + run < len(b) and a[i + run] == b[j + run]:
                run += 1
            if run > best:
                best = run
    return best


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def keyword_hit_preview(text: str, keywords: Iterable[str]) -> Optional[str]:
    normalized = wm_remove.normalize_keyword_text(text)
    if not normalized:
        return None
    normalized = normalized.replace("1d", "id").replace("ld", "id")
    for kw in keywords:
        raw_kw = str(kw or "")
        if raw_kw.startswith("regex:"):
            pattern = raw_kw[6:]
            try:
                if re.search(pattern, str(text or ""), re.IGNORECASE):
                    return raw_kw
            except re.error:
                pass
            continue
        nk = wm_remove.normalize_keyword_text(raw_kw)
        if not nk:
            continue
        if nk in normalized:
            return raw_kw
        if _has_cjk(nk) and len(normalized) >= 2 and normalized in nk:
            return raw_kw
        if nk.isdigit():
            text_digits = "".join(ch for ch in normalized if ch.isdigit())
            if not text_digits:
                continue
            if nk in text_digits:
                return raw_kw
            min_run = len(nk) if len(nk) <= 4 else max(5, len(nk) - 1)
            if _longest_common_digit_run(text_digits, nk) >= min_run:
                return raw_kw
            continue
        if nk.startswith("prp"):
            digits = "".join(ch for ch in nk if ch.isdigit())
            text_digits = "".join(ch for ch in normalized if ch.isdigit())
            if "prp" in normalized and (
                nk in normalized
                or (digits and _longest_common_digit_run(text_digits, digits) >= min(2, len(digits)))
            ):
                return raw_kw
        if nk.startswith("id") and any(ch.isdigit() for ch in nk):
            digits = "".join(ch for ch in nk if ch.isdigit())
            text_digits = "".join(ch for ch in normalized if ch.isdigit())
            if digits and digits in text_digits:
                return raw_kw
            if ("id" in normalized) and digits and _longest_common_digit_run(text_digits, digits) >= min(len(digits), 5):
                return raw_kw
    return None


def detect_image_ext(raw: bytes) -> str:
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if raw.startswith(b"BM"):
        return ".bmp"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return ".webp"
    if raw[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tif"
    return ".img"


def is_big_content_image(raw: bytes) -> Tuple[bool, int, int]:
    w, h = image_dims_from_bytes(raw)
    long_side = max(w, h)
    short_side = min(w, h)
    area = w * h
    if w <= 0 or h <= 0:
        return True, w, h
    is_chat_small = short_side <= 260 and long_side <= 960 and area <= 260000
    is_big = (long_side >= 900) or (short_side >= 320) or (area >= 320000)
    return (not is_chat_small) and is_big, w, h


def encode_with_original_ext(image_bytes: bytes, processed_bytes: bytes, original_ext: str) -> bytes:
    # The dynamic remover already returns JPEG bytes. For formats we can preserve, re-encode.
    if original_ext.lower() in (".jpg", ".jpeg"):
        return processed_bytes
    if not wm_remove._ensure_cv2():
        return processed_bytes
    cv2 = wm_remove._cv2
    np = wm_remove._np
    img = cv2.imdecode(np.frombuffer(processed_bytes, dtype="uint8"), cv2.IMREAD_COLOR)
    if img is None:
        return processed_bytes
    ext = original_ext.lower()
    encode_ext = ext if ext in (".png", ".bmp", ".webp", ".tif", ".tiff", ".jpg", ".jpeg") else ".png"
    params = []
    if encode_ext in (".jpg", ".jpeg"):
        params = [int(cv2.IMWRITE_JPEG_QUALITY), 92]
    elif encode_ext == ".png":
        params = [int(cv2.IMWRITE_PNG_COMPRESSION), 3]
    elif encode_ext == ".webp":
        params = [int(cv2.IMWRITE_WEBP_QUALITY), 92]
    ok, enc = cv2.imencode(encode_ext, img, params)
    if ok:
        return enc.tobytes()
    return processed_bytes


def crop_bytes_from_raw(raw: bytes, crop_box: str) -> Optional[bytes]:
    if not wm_remove._ensure_cv2():
        return None
    cv2 = wm_remove._cv2
    np = wm_remove._np
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return None
    img = cv2.imdecode(np.frombuffer(raw, dtype="uint8"), cv2.IMREAD_COLOR)
    if img is None:
        return None
    h, w = img.shape[:2]
    x0, y0, x1, y1 = wm_remove._clip_box(*box, w, h)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    ok, enc = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    return enc.tobytes() if ok else None


def build_color_only_probe(crop_bytes: bytes) -> Optional[bytes]:
    if not wm_remove._ensure_cv2():
        return None
    cv2 = wm_remove._cv2
    np = wm_remove._np
    img = cv2.imdecode(np.frombuffer(crop_bytes, dtype="uint8"), cv2.IMREAD_COLOR)
    if img is None:
        return None
    h, w = img.shape[:2]
    if h <= 0 or w <= 0:
        return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    b, g, r = cv2.split(img)
    # Looser for pale promotional text: allow light pink/red/purple with small saturation.
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    colored = (
        ((((hue <= 25) | (hue >= 155)) & (sat >= 6) & (val >= 95)))
        | (((hue >= 105) & (hue <= 165)) & (sat >= 6) & (val >= 90))
        | (((r.astype("int16") - g.astype("int16")) >= 6) & (r >= 120))
    )
    mask = (colored.astype("uint8") * 255)
    mask = cv2.medianBlur(mask, 3)
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1)
    if cv2.countNonZero(mask) < 12:
        return None
    canvas = np.full((h, w, 3), 255, dtype="uint8")
    canvas[mask > 0] = (0, 0, 0)
    scale = 2 if max(h, w) < 600 else 1
    if scale > 1:
        canvas = cv2.resize(canvas, (w * scale, h * scale), interpolation=cv2.INTER_CUBIC)
    ok, enc = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    return enc.tobytes() if ok else None


def horizontal_band_boxes(raw: bytes) -> List[str]:
    w, h = image_dims_from_bytes(raw)
    if w <= 0 or h <= 0:
        return []
    boxes = []
    band_h = max(56, min(120, int(h * 0.16)))
    step = max(28, int(band_h * 0.48))
    y = 0
    while y < h:
        y1 = min(h, y + band_h)
        boxes.append(f"0,{y},{w},{y1}")
        if y1 >= h:
            break
        y += step
    return boxes


def safe_suffix(image_key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", image_key)
    return cleaned[-10:] if cleaned else "image"


def image_keys_from_body(body) -> List[str]:
    if body is None:
        return []
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    out = []
    seen = set()
    for match in IMG_RE.findall(text):
        if match not in seen:
            seen.add(match)
            out.append(match)
    return out


def normalize_ts_ms(value) -> Optional[int]:
    if value is None:
        return None
    try:
        if isinstance(value, str):
            s = value.strip()
            if not s:
                return None
            if s.isdigit():
                n = int(s)
                return n if n > 10_000_000_000 else n * 1000
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return int(dt.timestamp() * 1000)
        n = int(value)
        return n if n > 10_000_000_000 else n * 1000
    except Exception:
        return None


def collect_inventory(days: List[str]) -> Dict[str, dict]:
    logs_dir = BASE_DIR / "logs"
    inventory: Dict[str, dict] = {}
    for day in days:
        path = logs_dir / f"ocr_events_{day}.jsonl"
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                image_key = str(ev.get("image_key") or "").strip()
                if not image_key or "#seg" in image_key:
                    continue
                ts = normalize_ts_ms(ev.get("ts") or ev.get("create_time") or ev.get("timestamp_ms"))
                if ts is None:
                    continue
                chat_id = str(ev.get("chat_id") or "").strip()
                if not chat_id.startswith("oc_"):
                    continue
                channel_uuid = str(ev.get("channel_uuid") or ev.get("channelUuid") or chat_id)
                channel_name = str(ev.get("channel_name") or "")
                message_id = str(ev.get("message_id") or "").strip()
                rec = inventory.get(image_key)
                if rec is None:
                    inventory[image_key] = {
                        "image_key": image_key,
                        "chat_id": chat_id,
                        "channel_uuid": channel_uuid,
                        "channel_name": channel_name,
                        "ts": ts,
                        "message_id": message_id if message_id.startswith("om_") else "",
                    }
                else:
                    if not rec.get("message_id") and message_id.startswith("om_"):
                        rec["message_id"] = message_id
    return inventory


def fetch_messages_for_chat(chat_id: str, start_ts: int, end_ts: int):
    start_sec = max(0, start_ts // 1000 - 300)
    end_sec = end_ts // 1000 + 600
    token = None
    out = []
    for _ in range(120):
        params = {
            "container_id_type": "chat",
            "container_id": chat_id,
            "page_size": 50,
            "sort_type": "ByCreateTimeAsc",
            "card_msg_content_type": "raw_card_content",
            "with_sender_name": "true",
        }
        if token:
            params["page_token"] = token
        else:
            params["start_time"] = str(start_sec)
        data = run_lark("get", "/open-apis/im/v1/messages", params=params, timeout=45)
        data_obj = (data or {}).get("data") or {}
        items = data_obj.get("items") or []
        stop = False
        for item in items:
            raw = str(item.get("create_time") or "")
            if raw.isdigit():
                n = int(raw)
                ct_sec = n // 1000 if n > 10_000_000_000 else n
                if ct_sec > end_sec:
                    stop = True
                    break
            out.append(item)
        if stop or not data_obj.get("has_more"):
            break
        token = data_obj.get("page_token")
        if not token:
            break
    return out


def backfill_message_ids(inventory: Dict[str, dict]):
    by_chat: Dict[str, List[dict]] = defaultdict(list)
    for rec in inventory.values():
        if not rec.get("message_id"):
            by_chat[rec["chat_id"]].append(rec)
    for chat_id, recs in by_chat.items():
        lo = min(r["ts"] for r in recs)
        hi = max(r["ts"] for r in recs)
        items = fetch_messages_for_chat(chat_id, lo, hi)
        local = {}
        for item in items:
            msg_id = item.get("message_id")
            body = ((item.get("body") or {}).get("content")) or ""
            for image_key in image_keys_from_body(body):
                local[image_key] = msg_id
        for rec in recs:
            msg_id = local.get(rec["image_key"])
            if msg_id:
                rec["message_id"] = msg_id


def download_original_image(image_key: str, message_id: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="wm_preview_") as tmpdir:
        tmp_path = Path(tmpdir) / f"{re.sub(r'[^A-Za-z0-9_-]', '', image_key) or 'image'}.bin"
        cmd = (
            f"& lark-cli im +messages-resources-download "
            f"--message-id '{message_id}' --file-key '{image_key}' "
            f"--type image --output '{tmp_path.name}' 2>&1"
        )
        proc = subprocess.Popen(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", cmd],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=build_env(),
            cwd=tmpdir,
            creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0,
        )
        try:
            stdout, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise RuntimeError(f"download timeout for {image_key}")
        if not tmp_path.exists() or tmp_path.stat().st_size == 0:
            out = stdout.decode("utf-8", errors="replace").strip()
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"download failed: {(out or err)[:300]}")
        return tmp_path.read_bytes()


def get_probe_api_key() -> str:
    load_env_files()
    for name in ("SILICONFLOW_API_KEY", "SILICONFLOW_API_TOKEN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise RuntimeError("missing SILICONFLOW_API_KEY")


def get_probe_url() -> str:
    load_env_files()
    return os.environ.get("SILICONFLOW_URL", "https://api.siliconflow.cn/v1/chat/completions").strip()


def get_probe_model() -> str:
    load_env_files()
    return os.environ.get("SILICONFLOW_OCR_MODEL", "PaddlePaddle/PaddleOCR-VL-1.5").strip()


def probe_crop_ocr(crop_bytes: bytes, timeout_sec: int = 30) -> str:
    url = get_probe_url()
    headers = {
        "Authorization": f"Bearer {get_probe_api_key()}",
        "Content-Type": "application/json",
    }
    b64 = base64.b64encode(crop_bytes).decode("ascii")
    payload = {
        "model": get_probe_model(),
        "temperature": 0,
        "max_tokens": 512,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                {"type": "text", "text": "Free OCR."},
            ],
        }],
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout_sec)
    if resp.status_code != 200:
        raise RuntimeError(f"probe HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    choice = (data.get("choices") or [{}])[0]
    return str((choice.get("message") or {}).get("content") or "").strip()


def _process_one_pass(raw: bytes, image_key: str, keywords: List[str]) -> Tuple[bytes, dict]:
    original_ext = detect_image_ext(raw)

    # ── 快速路径:本地 RapidOCR 精准定位水印行 ──────────────────────────────────
    if _wm_locate is not None and getattr(_wm_locate, "WM_OCR_LOCATE", True):
        try:
            loc_boxes, loc_stats = _wm_locate.locate_watermark_boxes(raw, keywords, image_key=image_key)
            if loc_boxes:
                out, rm_stats = wm_remove.remove_text_in_boxes(
                    raw, loc_boxes, image_key=image_key, aggressive=True
                )
                first = loc_boxes[0]
                # 合并多个命中框为一个代表框(用于 manifest 记录)
                xs = [b["box"][0] for b in loc_boxes] + [b["box"][2] for b in loc_boxes]
                ys = [b["box"][1] for b in loc_boxes] + [b["box"][3] for b in loc_boxes]
                union_cb = f"{min(xs)},{min(ys)},{max(xs)},{max(ys)}"
                kw_list = " | ".join(dict.fromkeys(b["keyword"] for b in loc_boxes))
                fields = {
                    "wm_detected": True,
                    "wm_reason": f"ocr_locate | {rm_stats.get('reason', '')}",
                    "wm_candidate_count": len(loc_boxes),
                    "original_ext": original_ext,
                    "wm_crop_box": union_cb,
                    "wm_probe_variant": "ocr_locate",
                    "wm_crop_text": first.get("text", "")[:160],
                    "wm_keyword": first.get("keyword"),
                    "wm_applied": rm_stats.get("applied"),
                    "wm_ms": (loc_stats.get("elapsed_ms") or 0) + (rm_stats.get("elapsed_ms") or 0),
                    "wm_mask_pixels": rm_stats.get("mask_pixels"),
                    "wm_target_box": union_cb,
                    "wm_seed_box": union_cb,
                    "wm_retry_applied": False,
                    "wm_retry_mask_pixels": 0,
                    "wm_eval_score": 0,
                    "wm_eval_text": "",
                    "wm_eval_mode": "glyph_inpaint",
                    "wm_match_count": len(loc_boxes),
                    "wm_focus_match_count": len(loc_boxes),
                    "wm_pass_regions": 1,
                    "wm_pass_keywords": kw_list,
                    "wm_pass_count": 1,
                }
                if rm_stats.get("applied"):
                    return encode_with_original_ext(raw, out, original_ext), fields
                # 定位到但去除失败,透传给 caller,让外层 process_one 走颜色路兜底
                return raw, fields
        except Exception:
            pass

    # ── 原颜色路径:HSV 聚类 + 外部 OCR 探针 ────────────────────────────────────
    candidates, cand_stats = wm_remove.watermark_candidate_crops(raw, image_key=image_key)
    fields = {
        "wm_detected": bool(candidates),
        "wm_reason": cand_stats.get("reason"),
        "wm_candidate_count": cand_stats.get("candidate_count"),
        "original_ext": original_ext,
    }
    cur = raw
    best_fields = dict(fields)
    best_match_count = 0
    applied_fields: List[dict] = []
    for cand in candidates:
        probe_items = [cand]
        try:
            subs = wm_remove.probe_subcrops(cur, cand.get("crop_box"))
            if subs:
                probe_items = subs + probe_items
        except Exception:
            pass
        matches = []
        for probe in probe_items:
            variants = [("raw", probe["crop_bytes"])]
            color_only = build_color_only_probe(probe["crop_bytes"])
            if color_only:
                variants.insert(0, ("color_only", color_only))
            for variant_name, variant_bytes in variants:
                try:
                    crop_text = probe_crop_ocr(variant_bytes)
                except Exception as exc:
                    fields["wm_reason"] = f"{cand_stats.get('reason')};probe_error:{type(exc).__name__}"
                    continue
                cleaned_crop = str(crop_text or "").strip()
                hit = keyword_hit_preview(cleaned_crop, keywords)
                fields.update({
                    "wm_crop_box": probe.get("crop_box"),
                    "wm_probe_variant": variant_name,
                    "wm_crop_text": cleaned_crop[:160],
                    "wm_keyword": hit,
                })
                if not hit:
                    continue
                matches.append({
                    "crop_box": probe.get("crop_box"),
                    "variant_name": variant_name,
                    "crop_text": cleaned_crop,
                    "keyword": hit,
                })
        if matches:
            primary = _pick_primary_match(matches, cur)
            keyword_norm = wm_remove.normalize_keyword_text(primary["keyword"] or "")
            selected_matches = select_focus_matches(cur, matches, keyword_norm)
            focus_box = union_crop_boxes([m["crop_box"] for m in selected_matches], cur)
            focus_box = refine_focus_box_from_matches(cur, focus_box, selected_matches)
            target_scale = 1.0
            retry_scale = 1.25
            if keyword_norm.startswith("id"):
                target_scale = 1.35
                retry_scale = 1.75
            elif ("prp" in keyword_norm) or ("微信" in primary["keyword"]) or ("小植物" in primary["keyword"]):
                target_scale = 1.2
                retry_scale = 1.5
            target_box = cleanup_target_box(focus_box, raw, pad_scale=target_scale)
            retry_box = cleanup_target_box(focus_box, raw, pad_scale=retry_scale)
            seed_box = tighten_seed_box(focus_box, raw)
            result = choose_best_removal(
                cur,
                image_key,
                keywords,
                target_box,
                retry_box,
                seed_box,
                prefer_strip=keyword_norm.startswith("id"),
                prefer_hard=(("prp" in keyword_norm) or ("微信" in primary["keyword"]) or ("小植物" in primary["keyword"])),
            )
            if keyword_norm.startswith("id") and _box_is_edge_dark(retry_box, cur):
                edge_result = _try_edge_rect_cleanup(cur, image_key, keywords, target_box, retry_box)
                if edge_result and edge_result["score"] <= result["score"] + 240:
                    result = edge_result
            fields.update({
                "wm_crop_box": focus_box,
                "wm_probe_variant": primary["variant_name"],
                "wm_crop_text": primary["crop_text"][:160],
                "wm_keyword": primary["keyword"],
                "wm_applied": result["applied"],
                "wm_ms": result["elapsed_ms"],
                "wm_mask_pixels": result["mask_pixels"],
                "wm_target_box": target_box,
                "wm_seed_box": seed_box,
                "wm_retry_applied": result["retry_applied"],
                "wm_retry_mask_pixels": result["retry_mask_pixels"],
                "wm_eval_score": result["score"],
                "wm_eval_text": result["eval_text"][:200],
                "wm_eval_mode": result["mode"],
                "wm_match_count": len(matches),
                "wm_focus_match_count": len(selected_matches),
                "wm_reason": f"keyword:{primary['keyword']};{result['reason']}",
            })
            if result["applied"]:
                cur = encode_with_original_ext(cur, result["bytes"], original_ext)
                applied_fields.append(dict(fields))
                best_fields = dict(fields)
                best_match_count = max(best_match_count, len(matches))
                continue
            if len(matches) >= best_match_count:
                best_match_count = len(matches)
                best_fields = dict(fields)
    if applied_fields:
        for applied in applied_fields:
            kw = str(applied.get("wm_keyword") or "")
            if not (("prp" in kw.lower()) or ("微信" in kw) or ("植物" in kw)):
                continue
            cleanup_box = str(applied.get("wm_target_box") or applied.get("wm_crop_box") or "")
            seed_box = str(applied.get("wm_seed_box") or cleanup_box)
            if not cleanup_box:
                continue
            cur2, wm = wm_remove.remove_watermark_by_dynamic_color(
                cur,
                cleanup_box,
                image_key=image_key,
                mode="inpaint_hard",
                seed_box=seed_box,
            )
            if wm.get("applied") and int(wm.get("mask_pixels") or 0) > 0:
                cur = encode_with_original_ext(cur, cur2, original_ext)
        merged = dict(applied_fields[-1])
        merged["wm_pass_regions"] = len(applied_fields)
        merged["wm_reason"] = " | ".join(str(f.get("wm_reason") or "") for f in applied_fields if f.get("wm_reason"))
        merged["wm_pass_keywords"] = " | ".join(str(f.get("wm_keyword") or "") for f in applied_fields if f.get("wm_keyword"))
        merged["wm_ms"] = sum(int(f.get("wm_ms") or 0) for f in applied_fields)
        merged["wm_mask_pixels"] = sum(int(f.get("wm_mask_pixels") or 0) for f in applied_fields)
        merged["wm_retry_mask_pixels"] = sum(int(f.get("wm_retry_mask_pixels") or 0) for f in applied_fields)
        return cur, merged
    weak_result = try_weak_edge_cleanup(raw, image_key, candidates)
    if weak_result and weak_result.get("applied"):
        best_fields.update({
            "wm_applied": True,
            "wm_ms": weak_result["elapsed_ms"],
            "wm_mask_pixels": weak_result["mask_pixels"],
            "wm_target_box": weak_result["target_box"],
            "wm_seed_box": weak_result["seed_box"],
            "wm_retry_applied": False,
            "wm_retry_mask_pixels": 0,
            "wm_eval_score": weak_result["score"],
            "wm_eval_text": "",
            "wm_eval_mode": weak_result["mode"],
            "wm_crop_box": weak_result["focus_box"],
            "wm_reason": f"weak_edge:{weak_result['reason']}",
        })
        return encode_with_original_ext(raw, weak_result["bytes"], original_ext), best_fields
    return raw, best_fields


def process_one(raw: bytes, image_key: str, keywords: List[str]) -> Tuple[bytes, dict]:
    cur = raw
    last_fields: dict = {}
    applied_fields: List[dict] = []
    for _idx in range(5):
        out_bytes, fields = _process_one_pass(cur, image_key, keywords)
        last_fields = fields
        if not fields.get("wm_applied") or out_bytes == cur:
            break
        applied_fields.append(fields)
        cur = out_bytes
    if not applied_fields:
        return cur, last_fields
    merged = dict(applied_fields[-1])
    merged["wm_pass_count"] = len(applied_fields)
    merged["wm_ms"] = sum(int(f.get("wm_ms") or 0) for f in applied_fields)
    merged["wm_mask_pixels"] = sum(int(f.get("wm_mask_pixels") or 0) for f in applied_fields)
    merged["wm_retry_mask_pixels"] = sum(int(f.get("wm_retry_mask_pixels") or 0) for f in applied_fields)
    merged["wm_reason"] = " | ".join(str(f.get("wm_reason") or "") for f in applied_fields if f.get("wm_reason"))
    merged["wm_pass_keywords"] = " | ".join(str(f.get("wm_keyword") or "") for f in applied_fields if f.get("wm_keyword"))
    return cur, merged


def output_path_for(root: Path, rec: dict, ext: str) -> Path:
    dt = datetime.fromtimestamp(rec["ts"] / 1000, TZ)
    out_dir = root / str(rec["channel_uuid"])
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / f"{dt:%Y%m%d%H%M%S}_{safe_suffix(rec['image_key'])}{ext}"


def expanded_crop_box(crop_box: str, raw: bytes, pad_scale: float = 1.0) -> str:
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return crop_box
    w, h = image_dims_from_bytes(raw)
    x0, y0, x1, y1 = box
    bw = x1 - x0
    bh = y1 - y0
    scale = max(0.8, pad_scale)
    pad_x = max(44, int(bw * 0.9 * scale))
    pad_y = max(18, int(bh * 0.55 * scale))
    ex0, ey0, ex1, ey1 = wm_remove._clip_box(x0 - pad_x, y0 - pad_y, x1 + pad_x, y1 + pad_y, max(w, x1), max(h, y1))
    return f"{ex0},{ey0},{ex1},{ey1}"


def tighten_seed_box(crop_box: str, raw: bytes) -> str:
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return crop_box
    w, h = image_dims_from_bytes(raw)
    x0, y0, x1, y1 = box
    bw = x1 - x0
    bh = y1 - y0
    pad_x = min(4, max(1, int(bw * 0.01)))
    pad_top = min(4, max(1, int(bh * 0.03)))
    pad_bottom = 0
    sx0, sy0, sx1, sy1 = wm_remove._clip_box(x0 - pad_x, y0 - pad_top, x1 + pad_x, y1 + pad_bottom, max(w, x1), max(h, y1))
    return f"{sx0},{sy0},{sx1},{sy1}"


def union_crop_boxes(crop_boxes: List[str], raw: bytes) -> str:
    boxes = []
    w, h = image_dims_from_bytes(raw)
    for crop_box in crop_boxes:
        box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
        if not box:
            continue
        boxes.append(wm_remove._clip_box(*box, w, h))
    if not boxes:
        return crop_boxes[0] if crop_boxes else ""
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes)
    y1 = max(b[3] for b in boxes)
    return f"{x0},{y0},{x1},{y1}"


def cleanup_target_box(crop_box: str, raw: bytes, pad_scale: float = 1.0) -> str:
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return crop_box
    w, h = image_dims_from_bytes(raw)
    x0, y0, x1, y1 = box
    bw = x1 - x0
    bh = y1 - y0
    scale = max(0.8, pad_scale)
    pad_x = min(12, max(4, int(bw * 0.03 * scale)))
    pad_top = min(8, max(3, int(bh * 0.05 * scale)))
    pad_bottom = min(2, max(0, int(bh * 0.01 * scale)))
    tx0, ty0, tx1, ty1 = wm_remove._clip_box(x0 - pad_x, y0 - pad_top, x1 + pad_x, y1 + pad_bottom, max(w, x1), max(h, y1))
    return f"{tx0},{ty0},{tx1},{ty1}"


def _match_is_strong(match: dict) -> bool:
    normalized = wm_remove.normalize_keyword_text(match.get("crop_text") or "")
    keyword = wm_remove.normalize_keyword_text(match.get("keyword") or "")
    text = normalized + keyword
    return any(token in text for token in ("prp", "100079", "100189", "微信", "vx"))


def _match_weight(match: dict) -> int:
    normalized = wm_remove.normalize_keyword_text(match.get("crop_text") or "")
    keyword = wm_remove.normalize_keyword_text(match.get("keyword") or "")
    text = normalized + keyword
    weight = 1
    if any(token in text for token in ("prp", "100079", "100189")):
        weight += 3
    if any(token in text for token in ("id", "vx", "微信")):
        weight += 2
    if len(keyword) >= 4:
        weight += 1
    return weight


def _boxes_overlap(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _box_gap(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> Tuple[int, int]:
    gap_x = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    gap_y = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    return gap_x, gap_y


def _box_area(box: Tuple[int, int, int, int]) -> int:
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _box_contains(outer: Tuple[int, int, int, int], inner: Tuple[int, int, int, int], pad: int = 0) -> bool:
    return (
        outer[0] <= inner[0] + pad
        and outer[1] <= inner[1] + pad
        and outer[2] >= inner[2] - pad
        and outer[3] >= inner[3] - pad
    )


def _group_match_infos(match_infos: List[dict], x_gap_limit: int, y_gap_limit: int) -> List[List[dict]]:
    if not match_infos:
        return []
    groups: List[List[dict]] = []
    used = [False] * len(match_infos)
    for idx in range(len(match_infos)):
        if used[idx]:
            continue
        used[idx] = True
        queue = [idx]
        group: List[dict] = []
        while queue:
            cur = queue.pop()
            info = match_infos[cur]
            group.append(info)
            for other_idx in range(len(match_infos)):
                if used[other_idx]:
                    continue
                other = match_infos[other_idx]
                gap_x, gap_y = _box_gap(info["box"], other["box"])
                if gap_x <= x_gap_limit and gap_y <= y_gap_limit:
                    used[other_idx] = True
                    queue.append(other_idx)
        groups.append(group)
    return groups


def _pick_primary_match(matches: List[dict], raw: bytes) -> dict:
    w, h = image_dims_from_bytes(raw)
    best = None
    best_key = None
    for match in matches:
        box = wm_remove._parse_crop_box(match.get("crop_box")) if hasattr(wm_remove, "_parse_crop_box") else None
        if not box:
            continue
        clipped = wm_remove._clip_box(*box, w, h)
        area = _box_area(clipped)
        variant_rank = 0 if match.get("variant_name") == "color_only" else 1
        key = (-_match_weight(match), area, variant_rank)
        if best is None or key < best_key:
            best = match
            best_key = key
    return best or matches[0]


def select_focus_matches(raw: bytes, matches: List[dict], keyword_norm: str) -> List[dict]:
    if len(matches) <= 1:
        return matches
    w, h = image_dims_from_bytes(raw)
    promo = ("prp" in keyword_norm) or ("id" in keyword_norm) or ("vx" in keyword_norm)
    infos = []
    for match in matches:
        box = wm_remove._parse_crop_box(match.get("crop_box")) if hasattr(wm_remove, "_parse_crop_box") else None
        if not box:
            continue
        clipped = wm_remove._clip_box(*box, w, h)
        infos.append({
            "match": match,
            "box": clipped,
            "area": _box_area(clipped),
            "weight": _match_weight(match) + (1 if match.get("variant_name") == "color_only" else 0),
        })
    if len(infos) <= 1:
        return matches
    min_area = max(1, min(info["area"] for info in infos))
    kept = []
    for info in sorted(infos, key=lambda item: (item["area"], -item["weight"])):
        large_container = False
        for other in infos:
            if other is info or other["area"] >= info["area"]:
                continue
            if _box_contains(info["box"], other["box"], pad=6):
                area_limit = 2.4 if promo else 3.6
                if info["area"] >= int(other["area"] * area_limit):
                    large_container = True
                    break
        if not large_container:
            kept.append(info)
    if not kept:
        kept = infos
    if promo:
        area_cap = max(int(min_area * 2.8), min_area + 9000)
        promo_kept = [info for info in kept if info["area"] <= area_cap or info["weight"] >= 5]
        if promo_kept:
            kept = promo_kept
    x_gap_limit = max(18, int(w * 0.03))
    y_gap_limit = max(12, int(h * 0.018))
    best_group = None
    best_score = None
    for group in _group_match_infos(kept, x_gap_limit, y_gap_limit):
        gx0 = min(info["box"][0] for info in group)
        gy0 = min(info["box"][1] for info in group)
        gx1 = max(info["box"][2] for info in group)
        gy1 = max(info["box"][3] for info in group)
        group_area = _box_area((gx0, gy0, gx1, gy1))
        score = sum(info["weight"] * 100 for info in group) - int(group_area / 40)
        if promo:
            score -= int(group_area / 24)
        score += len(group) * 60
        if best_score is None or score > best_score:
            best_score = score
            best_group = group
    if not best_group:
        best_group = kept
    ordered = [info["match"] for info in sorted(best_group, key=lambda item: (-item["weight"], item["area"]))]
    return ordered or matches


def _group_seed_components(components: List[dict], x_gap_limit: int, y_gap_limit: int) -> List[List[dict]]:
    if not components:
        return []
    groups: List[List[dict]] = []
    used = [False] * len(components)
    for idx in range(len(components)):
        if used[idx]:
            continue
        used[idx] = True
        queue = [idx]
        group: List[dict] = []
        while queue:
            cur = queue.pop()
            comp = components[cur]
            group.append(comp)
            box_a = (comp["x0"], comp["y0"], comp["x1"], comp["y1"])
            for other_idx in range(len(components)):
                if used[other_idx]:
                    continue
                other = components[other_idx]
                box_b = (other["x0"], other["y0"], other["x1"], other["y1"])
                gap_x, gap_y = _box_gap(box_a, box_b)
                if gap_x <= x_gap_limit and gap_y <= y_gap_limit:
                    used[other_idx] = True
                    queue.append(other_idx)
        groups.append(group)
    return groups


def _group_box(group: List[dict]) -> Tuple[int, int, int, int]:
    return (
        min(comp["x0"] for comp in group),
        min(comp["y0"] for comp in group),
        max(comp["x1"] for comp in group),
        max(comp["y1"] for comp in group),
    )


def refine_focus_box_from_matches(raw: bytes, focus_box: str, matches: List[dict]) -> str:
    if not wm_remove._ensure_cv2():
        return focus_box
    box = wm_remove._parse_crop_box(focus_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return focus_box
    cv2 = wm_remove._cv2
    np = wm_remove._np
    img = cv2.imdecode(np.frombuffer(raw, dtype="uint8"), cv2.IMREAD_COLOR)
    if img is None:
        return focus_box
    h, w = img.shape[:2]
    x0, y0, x1, y1 = wm_remove._clip_box(*box, w, h)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    seed = wm_remove._watermark_seed_mask(hsv, img)
    roi = seed[y0:y1, x0:x1]
    if roi.size == 0 or cv2.countNonZero(roi) == 0:
        return focus_box
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(roi, 8)
    comps = []
    for idx in range(1, num_labels):
        cx, cy, bw, bh, area = [int(v) for v in stats[idx]]
        if area < 5:
            continue
        comps.append({
            "x0": x0 + cx,
            "y0": y0 + cy,
            "x1": x0 + cx + bw,
            "y1": y0 + cy + bh,
            "cy": y0 + cy + bh / 2.0,
            "area": area,
        })
    if not comps:
        return focus_box
    group_x_gap = max(18, int((x1 - x0) * 0.08))
    group_y_gap = max(12, int((y1 - y0) * 0.12))
    comp_groups = _group_seed_components(comps, group_x_gap, group_y_gap)
    strong_matches = [m for m in matches if _match_is_strong(m)]
    if not strong_matches:
        strong_matches = matches
    match_infos = []
    for match in strong_matches:
        mbox = wm_remove._parse_crop_box(match.get("crop_box")) if hasattr(wm_remove, "_parse_crop_box") else None
        if not mbox:
            continue
        match_infos.append({
            "box": wm_remove._clip_box(*mbox, w, h),
            "weight": _match_weight(match),
            "text": wm_remove.normalize_keyword_text(match.get("crop_text") or ""),
        })
    if not match_infos:
        return focus_box
    focus_h = max(1, y1 - y0)
    focus_w = max(1, x1 - x0)
    best_group = None
    best_score = None
    for group in comp_groups:
        gx0, gy0, gx1, gy1 = _group_box(group)
        group_area = sum(comp["area"] for comp in group)
        group_box = (gx0, gy0, gx1, gy1)
        overlap_score = 0
        right_weight = 0
        for info in match_infos:
            gap_x, gap_y = _box_gap(group_box, info["box"])
            if _boxes_overlap(group_box, info["box"]):
                overlap_score += info["weight"] * 12
                if "prp" in info["text"] or "100079" in info["text"] or "100189" in info["text"]:
                    right_weight += info["weight"] * 8
            elif gap_x <= max(16, int(focus_w * 0.06)) and gap_y <= max(12, int(focus_h * 0.08)):
                overlap_score += info["weight"] * 5
        if overlap_score <= 0:
            continue
        upper_bonus = 12 if gy0 <= y0 + int(focus_h * 0.55) else 0
        right_bonus = 10 if gx1 >= x0 + int(focus_w * 0.58) else 0
        lower_penalty = 0
        if gy0 >= y0 + int(focus_h * 0.62) and gx1 <= x0 + int(focus_w * 0.62):
            lower_penalty += 18
        score = overlap_score + right_weight + upper_bonus + right_bonus + min(18, group_area // 140) - lower_penalty
        if best_score is None or score > best_score:
            best_score = score
            best_group = group
    if not best_group:
        return focus_box
    rx0, ry0, rx1, ry1 = _group_box(best_group)
    pad_x = min(12, max(4, int((rx1 - rx0) * 0.04)))
    pad_top = min(8, max(4, int((ry1 - ry0) * 0.08)))
    pad_bottom = min(2, max(0, int((ry1 - ry0) * 0.02)))
    rx0, ry0, rx1, ry1 = wm_remove._clip_box(rx0 - pad_x, ry0 - pad_top, rx1 + pad_x, ry1 + pad_bottom, w, h)
    return f"{rx0},{ry0},{rx1},{ry1}"


def evaluate_removed_output(raw: bytes, crop_box: str, keywords: List[str]) -> Tuple[int, str]:
    texts: List[str] = []
    hits = 0
    for probe_box in (crop_box, expanded_crop_box(crop_box, raw, pad_scale=0.6)):
        crop_bytes = crop_bytes_from_raw(raw, probe_box)
        if not crop_bytes:
            continue
        variants = [crop_bytes]
        color_only = build_color_only_probe(crop_bytes)
        if color_only:
            variants.insert(0, color_only)
        for variant in variants:
            try:
                text = probe_crop_ocr(variant, timeout_sec=20)
            except Exception:
                continue
            cleaned = str(text or "").strip()
            if not cleaned:
                continue
            texts.append(cleaned)
            normalized = wm_remove.normalize_keyword_text(cleaned)
            if keyword_hit_preview(cleaned, keywords):
                hits += 3
            if "prp" in normalized:
                hits += 2
            for token in ("100079", "100189", "植物微信", "小植物", "大小植物"):
                if token and wm_remove.normalize_keyword_text(token) in normalized:
                    hits += 1
    score = hits * 1000
    return score, " | ".join(texts)


def small_colored_residual_penalty(raw: bytes, crop_box: str) -> int:
    if not wm_remove._ensure_cv2():
        return 0
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return 0
    cv2 = wm_remove._cv2
    np = wm_remove._np
    img = cv2.imdecode(np.frombuffer(raw, dtype="uint8"), cv2.IMREAD_COLOR)
    if img is None:
        return 0
    h, w = img.shape[:2]
    x0, y0, x1, y1 = wm_remove._clip_box(*box, w, h)
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        return 0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(roi, cv2.COLOR_BGR2LAB)
    b_chan, g_chan, r_chan = cv2.split(roi)
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    a_chan = lab[:, :, 1].astype("int16")
    b_lab = lab[:, :, 2].astype("int16")
    delta = roi.max(axis=2).astype("int16") - roi.min(axis=2).astype("int16")
    chroma = abs(a_chan - 128) + abs(b_lab - 128)
    weak = (
        ((((hue <= 26) | (hue >= 160)) & (sat >= 16) & (val >= 36)))
        | (((hue >= 95) & (hue <= 160) & (sat >= 16) & (val >= 30)))
        | ((((r_chan.astype("int16") - g_chan.astype("int16")) >= 5) & (r_chan >= 44) & (delta >= 10)))
        | ((((b_chan.astype("int16") - g_chan.astype("int16")) >= 5) & (b_chan >= 40) & (delta >= 10)))
    ).astype("uint8") * 255
    weak[(delta < 8) & (sat < 12) & (chroma < 20)] = 0
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(weak, 8)
    keep_pixels = 0
    keep_components = 0
    roi_h, roi_w = weak.shape[:2]
    for idx in range(1, num_labels):
        _cx, _cy, bw, bh, area = [int(v) for v in stats[idx]]
        if not (2 <= area <= 1400):
            continue
        if bw > max(58, int(roi_w * 0.28)) or bh > max(34, int(roi_h * 0.30)):
            continue
        density = area / max(1.0, float(bw * bh))
        if density >= 0.94:
            continue
        comp = labels == idx
        comp_sat = float(sat[comp].mean()) if comp.any() else 0.0
        comp_delta = float(delta[comp].mean()) if comp.any() else 0.0
        comp_chroma = float(chroma[comp].mean()) if comp.any() else 0.0
        if comp_sat < 14 and comp_delta < 10 and comp_chroma < 22:
            continue
        keep_pixels += area
        keep_components += 1
    return keep_pixels * 3 + keep_components * 120


def visual_change_penalty(before: bytes, after: bytes, crop_box: str) -> int:
    if not wm_remove._ensure_cv2():
        return 0
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return 0
    cv2 = wm_remove._cv2
    np = wm_remove._np
    img_before = cv2.imdecode(np.frombuffer(before, dtype="uint8"), cv2.IMREAD_COLOR)
    img_after = cv2.imdecode(np.frombuffer(after, dtype="uint8"), cv2.IMREAD_COLOR)
    if img_before is None or img_after is None:
        return 0
    h = min(img_before.shape[0], img_after.shape[0])
    w = min(img_before.shape[1], img_after.shape[1])
    x0, y0, x1, y1 = wm_remove._clip_box(*box, w, h)
    if x1 <= x0 or y1 <= y0:
        return 0
    before_roi = img_before[y0:y1, x0:x1]
    after_roi = img_after[y0:y1, x0:x1]
    if before_roi.size == 0 or after_roi.size == 0:
        return 0
    diff = cv2.absdiff(before_roi, after_roi)
    gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    changed_pixels = int((gray >= 14).sum())
    total_pixels = max(1, gray.size)
    changed_ratio = changed_pixels / float(total_pixels)
    mean_diff = float(gray.mean())
    return int(changed_ratio * 700) + int(mean_diff * 10)


def _box_is_edge_dark(crop_box: str, raw: bytes) -> bool:
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box or not wm_remove._ensure_cv2():
        return False
    cv2 = wm_remove._cv2
    np = wm_remove._np
    img = cv2.imdecode(np.frombuffer(raw, dtype="uint8"), cv2.IMREAD_COLOR)
    if img is None:
        return False
    h, w = img.shape[:2]
    x0, y0, x1, y1 = wm_remove._clip_box(*box, w, h)
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        return False
    edge_gap = min(x0, y0, max(0, w - x1), max(0, h - y1))
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    dark_ratio = float((gray <= 92).sum()) / float(max(1, gray.size))
    return edge_gap <= max(28, int(min(w, h) * 0.08)) and dark_ratio >= 0.72


def _is_small_edge_candidate(crop_box: str, raw: bytes) -> bool:
    box = wm_remove._parse_crop_box(crop_box) if hasattr(wm_remove, "_parse_crop_box") else None
    if not box:
        return False
    w, h = image_dims_from_bytes(raw)
    x0, y0, x1, y1 = wm_remove._clip_box(*box, w, h)
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    area_ratio = (bw * bh) / max(1.0, float(w * h))
    edge_hit = y0 <= max(140, int(h * 0.16)) or y1 >= h - max(150, int(h * 0.16))
    return edge_hit and area_ratio <= 0.10 and bh <= max(180, int(h * 0.24))


def try_weak_edge_cleanup(raw: bytes, image_key: str, candidates: List[dict]) -> Optional[dict]:
    eligible = [cand for cand in candidates if _is_small_edge_candidate(str(cand.get("crop_box") or ""), raw)]
    if not eligible:
        return None
    best = None
    for cand in eligible[:4]:
        focus_box = str(cand.get("crop_box") or "")
        parsed_focus = wm_remove._parse_crop_box(focus_box) if hasattr(wm_remove, "_parse_crop_box") else None
        if not parsed_focus:
            continue
        w, h = image_dims_from_bytes(raw)
        fx0, fy0, fx1, fy1 = wm_remove._clip_box(*parsed_focus, w, h)
        target_box = cleanup_target_box(focus_box, raw, pad_scale=1.05)
        retry_box = cleanup_target_box(focus_box, raw, pad_scale=1.2)
        seed_box = tighten_seed_box(focus_box, raw)
        before_penalty = small_colored_residual_penalty(raw, retry_box)
        cur, wm = wm_remove.remove_watermark_by_dynamic_color(
            raw,
            target_box,
            image_key=image_key,
            mode="inpaint_hard",
            seed_box=seed_box,
        )
        if not wm.get("applied"):
            continue
        after_penalty = small_colored_residual_penalty(cur, retry_box)
        visual_penalty = visual_change_penalty(raw, cur, retry_box)
        edge_dist = min(fy0, max(0, h - fy1))
        score = after_penalty + visual_penalty + int(wm.get("mask_pixels") or 0) // 140 + edge_dist * 4
        improved = after_penalty <= max(140, int(before_penalty * 0.65)) or (before_penalty - after_penalty) >= 220
        if not improved:
            continue
        candidate = {
            "applied": True,
            "bytes": cur,
            "reason": str(wm.get("reason") or "dynamic_color_inpaint_hard"),
            "elapsed_ms": int(wm.get("elapsed_ms") or 0),
            "mask_pixels": int(wm.get("mask_pixels") or 0),
            "retry_applied": False,
            "retry_mask_pixels": 0,
            "score": score,
            "eval_text": "",
            "mode": "weak_edge_inpaint_hard",
            "focus_box": focus_box,
            "target_box": target_box,
            "seed_box": seed_box,
        }
        if best is None or candidate["score"] < best["score"]:
            best = candidate
    return best


def _try_edge_rect_cleanup(raw: bytes, image_key: str, keywords: List[str], target_box: str, retry_box: str) -> Optional[dict]:
    best = None
    for box in (target_box, retry_box):
        out_bytes, wm = wm_remove.wipe_box_full_rect(raw, box, image_key=image_key)
        if not wm.get("applied"):
            continue
        score, eval_text = evaluate_removed_output(out_bytes, box, keywords)
        score += visual_change_penalty(raw, out_bytes, box)
        score += int(wm.get("mask_pixels") or 0) // 120
        candidate = {
            "applied": True,
            "bytes": out_bytes,
            "reason": str(wm.get("reason") or "full_rect_inpaint"),
            "elapsed_ms": int(wm.get("elapsed_ms") or 0),
            "mask_pixels": int(wm.get("mask_pixels") or 0),
            "retry_applied": False,
            "retry_mask_pixels": 0,
            "score": score,
            "eval_text": eval_text,
            "mode": "full_rect_inpaint",
        }
        if best is None or candidate["score"] < best["score"]:
            best = candidate
    return best


def choose_best_removal(raw: bytes, image_key: str, keywords: List[str], target_box: str, retry_box: str, seed_box: str, prefer_strip: bool = False, prefer_hard: bool = False) -> dict:
    best = {
        "applied": False,
        "bytes": raw,
        "reason": "no_candidate",
        "elapsed_ms": 0,
        "mask_pixels": 0,
        "retry_applied": False,
        "retry_mask_pixels": 0,
        "score": 10**9,
        "eval_text": "",
        "mode": "",
    }
    best_strip = None
    candidates = []
    plans = [
        ("strip", [("strip", target_box)]),
        ("strip_retry", [("strip", target_box), ("strip", retry_box)]),
        ("strip_then_inpaint", [("strip", target_box), ("inpaint", retry_box)]),
        ("inpaint", [("inpaint", target_box)]),
        ("inpaint_then_strip", [("inpaint", target_box), ("strip", retry_box)]),
        ("inpaint_retry", [("inpaint", target_box), ("inpaint", retry_box)]),
    ]
    if prefer_hard:
        plans = [
            ("inpaint_hard", [("inpaint_hard", target_box)]),
            ("inpaint_hard_retry", [("inpaint_hard", target_box), ("inpaint_hard", retry_box)]),
            ("strip_then_inpaint_hard", [("strip", target_box), ("inpaint_hard", retry_box)]),
        ] + plans
    for plan_name, steps in plans:
        cur = raw
        total_ms = 0
        total_mask = 0
        retry_applied = False
        retry_mask = 0
        applied = False
        last_reason = "not_applied"
        for idx, (mode, box) in enumerate(steps):
            cur2, wm = wm_remove.remove_watermark_by_dynamic_color(cur, box, image_key=image_key, mode=mode, seed_box=seed_box)
            total_ms += int(wm.get("elapsed_ms") or 0)
            total_mask += int(wm.get("mask_pixels") or 0)
            if wm.get("applied"):
                cur = cur2
                applied = True
                last_reason = str(wm.get("reason") or mode)
                if idx > 0:
                    retry_applied = True
                    retry_mask += int(wm.get("mask_pixels") or 0)
            else:
                last_reason = str(wm.get("reason") or mode)
        if not applied:
            continue
        hit_score, eval_text = evaluate_removed_output(cur, target_box, keywords)
        visual_penalty = visual_change_penalty(raw, cur, retry_box)
        mask_penalty = total_mask // 120
        residual_penalty = 0
        score = hit_score
        score += visual_penalty
        score += mask_penalty
        if prefer_hard:
            residual_penalty = small_colored_residual_penalty(cur, retry_box)
            score += residual_penalty
        if "inpaint" in plan_name:
            score += 180
        if prefer_strip:
            if "strip" in plan_name and "inpaint" not in plan_name:
                score -= 220
            elif "inpaint" in plan_name:
                score += 220
        if prefer_hard:
            if plan_name == "strip_then_inpaint_hard":
                score -= 320
            elif plan_name.startswith("inpaint_hard"):
                score -= 140
            elif plan_name == "strip":
                score += 90
        candidate = {
            "applied": True,
            "bytes": cur,
            "reason": last_reason,
            "elapsed_ms": total_ms,
            "mask_pixels": total_mask,
            "retry_applied": retry_applied,
            "retry_mask_pixels": retry_mask,
            "score": score,
            "eval_text": eval_text,
            "mode": plan_name,
            "hit_score": hit_score,
            "visual_penalty": visual_penalty,
            "mask_penalty": mask_penalty,
            "residual_penalty": residual_penalty,
        }
        candidates.append(candidate)
        if "strip" in plan_name and "inpaint" not in plan_name:
            if best_strip is None or score < best_strip["score"]:
                best_strip = candidate
        if score < best["score"]:
            best = candidate
        if score == 0:
            return candidate
    if prefer_strip and best_strip is not None:
        return best_strip
    if prefer_hard and candidates:
        combo = next((cand for cand in candidates if cand["mode"] == "strip_then_inpaint_hard"), None)
        if combo and combo["hit_score"] <= best.get("hit_score", 10**9):
            near_score = combo["score"] <= best["score"] + 120
            near_visual = combo["visual_penalty"] <= best.get("visual_penalty", 10**9) + 120
            near_residual = combo["residual_penalty"] <= best.get("residual_penalty", 10**9) + 600
            if near_score and near_visual and near_residual:
                return combo
    return best


def load_existing_records(manifest_path: Path) -> Dict[str, dict]:
    if not manifest_path.exists():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for rec in data.get("records", []):
        image_key = str(rec.get("image_key") or "").strip()
        status = str(rec.get("status") or "").strip()
        if image_key and status:
            out[image_key] = rec
    return out


def write_manifest(manifest_path: Path, *, total: int, ready: int, output_root: Path, big_images_only: bool, records: List[dict]):
    manifest = {
        "generated_at": datetime.now(TZ).isoformat(),
        "total_images": total,
        "ready_with_message_id": ready,
        "processed_records": len(records),
        "output_root": str(output_root),
        "big_images_only": big_images_only,
        "records": records,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def process_inventory(inventory: Dict[str, dict], output_root: Path, manifest_path: Path, *, big_images_only: bool = False):
    keywords = load_watermark_keywords()
    existing = load_existing_records(manifest_path)
    records = list(existing.values())
    done_keys = set(existing.keys())
    total = len(inventory)
    ready = [r for r in sorted(inventory.values(), key=lambda x: (x["ts"], x["image_key"])) if r.get("message_id")]
    missing = [r for r in sorted(inventory.values(), key=lambda x: (x["ts"], x["image_key"])) if not r.get("message_id")]
    for rec in missing:
        if rec["image_key"] in done_keys:
            continue
        row = dict(rec)
        row["status"] = "missing_message_id"
        records.append(row)
        done_keys.add(rec["image_key"])
    for idx, rec in enumerate(ready, 1):
        if rec["image_key"] in done_keys:
            continue
        row = dict(rec)
        try:
            raw = download_original_image(rec["image_key"], rec["message_id"])
            is_big, width, height = is_big_content_image(raw)
            row["width"] = width
            row["height"] = height
            if big_images_only and not is_big:
                row["status"] = "skipped_small_image"
                records.append(row)
                if idx % 10 == 0 or idx == len(ready):
                    manifest = {
                        "generated_at": datetime.now(TZ).isoformat(),
                        "total_images": total,
                        "ready_with_message_id": len(ready),
                        "processed_records": len(records),
                        "output_root": str(output_root),
                        "big_images_only": big_images_only,
                        "records": records,
                    }
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(f"[wm-preview] processed {idx}/{len(ready)}", flush=True)
                continue
            ext = detect_image_ext(raw)
            out_bytes, fields = process_one(raw, rec["image_key"], keywords)
            out_path = output_path_for(output_root, rec, ext)
            out_path.write_bytes(out_bytes)
            row.update(fields)
            row["status"] = "saved"
            row["output_path"] = str(out_path)
            row["output_bytes"] = len(out_bytes)
        except Exception as exc:
            row["status"] = f"error:{type(exc).__name__}"
            row["error"] = str(exc)[:300]
        records.append(row)
        done_keys.add(rec["image_key"])
        if idx % 10 == 0 or idx == len(ready):
            write_manifest(
                manifest_path,
                total=total,
                ready=len(ready),
                output_root=output_root,
                big_images_only=big_images_only,
                records=records,
            )
            print(f"[wm-preview] processed {idx}/{len(ready)}", flush=True)
    write_manifest(
        manifest_path,
        total=total,
        ready=len(ready),
        output_root=output_root,
        big_images_only=big_images_only,
        records=records,
    )
    return records


def parse_args():
    parser = argparse.ArgumentParser(description="Generate watermark-removed preview images without touching OCR runtime.")
    parser.add_argument("--days", nargs="+", help="Days like 2026-07-03 2026-07-04")
    parser.add_argument("--output-root", default=str(BASE_DIR / "pic" / "_wm_preview"))
    parser.add_argument("--manifest", default=str(BASE_DIR / "pic" / "_wm_preview_manifest.json"))
    parser.add_argument("--image-key")
    parser.add_argument("--message-id")
    parser.add_argument("--channel-uuid", default="manual")
    parser.add_argument("--channel-name", default="manual")
    parser.add_argument("--ts", help="Timestamp ms or ISO time for single-image mode")
    parser.add_argument("--big-images-only", action="store_true", help="Skip chat-like small images and only process larger content images")
    return parser.parse_args()


def main():
    load_env_files()
    args = parse_args()
    output_root = Path(args.output_root)
    manifest_path = Path(args.manifest)
    output_root.mkdir(parents=True, exist_ok=True)

    if args.image_key and args.message_id:
        ts = normalize_ts_ms(args.ts) or int(time.time() * 1000)
        inventory = {
            args.image_key: {
                "image_key": args.image_key,
                "chat_id": "",
                "channel_uuid": args.channel_uuid,
                "channel_name": args.channel_name,
                "ts": ts,
                "message_id": args.message_id,
            }
        }
    else:
        if not args.days:
            raise SystemExit("single-image mode requires --image-key and --message-id, or provide --days")
        inventory = collect_inventory(args.days)
        backfill_message_ids(inventory)

    records = process_inventory(inventory, output_root, manifest_path, big_images_only=args.big_images_only)
    counts = defaultdict(int)
    for rec in records:
        counts[rec.get("status") or "unknown"] += 1
    applied = sum(1 for rec in records if rec.get("status") == "saved" and rec.get("wm_applied"))
    print(json.dumps({
        "total_images": len(inventory),
        "counts": dict(sorted(counts.items())),
        "wm_applied_saved": applied,
        "big_images_only": args.big_images_only,
        "output_root": str(output_root),
        "manifest": str(manifest_path),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
