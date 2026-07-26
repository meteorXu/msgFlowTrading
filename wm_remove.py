"""
wm_remove.py - OpenCV 去除红色引流水印(抽象方法,供 OCR 前预处理调用)。

设计:
- remove_red_watermark(image_bytes, image_key=None) -> (out_bytes, stats)
- 先用 HSV 红色像素占比做"廉价门控":占比低于阈值直接跳过(几乎零成本),
  只有确有红水印才真正 inpaint,避免对无水印图白花 CPU。
- 容错:cv2/numpy 不可用或解码失败 → 原样返回,applied=False,绝不阻断 OCR。
- stats 含 image_key / red_ratio / elapsed_ms / applied / 尺寸,便于日志定位。

阈值可用环境变量覆盖:
  WM_RED_MIN_RATIO   红像素占比门控(默认 0.0006)
  WM_RED_PROBE_MIN_RATIO 红区关键词探测门控(默认 0.00015)
  WM_RED_S_MIN       红色饱和度下限(默认 80)
  WM_RED_V_MIN       红色明度下限(默认 80)
  WM_INPAINT_RADIUS  inpaint 半径(默认 3)
  WM_DILATE          掩膜膨胀像素(默认 2)
"""
import os
import re
import time as _time

WM_RED_MIN_RATIO = float(os.environ.get("WM_RED_MIN_RATIO", "0.0006"))
WM_RED_PROBE_MIN_RATIO = float(os.environ.get("WM_RED_PROBE_MIN_RATIO", "0.00015"))
WM_RED_S_MIN = int(os.environ.get("WM_RED_S_MIN", "80"))
WM_RED_V_MIN = int(os.environ.get("WM_RED_V_MIN", "80"))
WM_INPAINT_RADIUS = int(os.environ.get("WM_INPAINT_RADIUS", "3"))
WM_DILATE = int(os.environ.get("WM_DILATE", "2"))
# 尺寸门控:只对"小聊天截图"去水印(红=水印盖文字)。大图(图表/研报/红标题/个股名)
# 的红多是有效正文,去掉会毁数据,故跳过。实测断层:聊天图 ≤496×267,内容图 ≥643×427。
WM_MAX_W = int(os.environ.get("WM_MAX_W", "560"))
WM_MAX_H = int(os.environ.get("WM_MAX_H", "360"))
WM_CROP_PAD = int(os.environ.get("WM_CROP_PAD", "24"))
WM_CROP_MAX_SIDE = int(os.environ.get("WM_CROP_MAX_SIDE", "900"))
WM_CROP_MIN_COMPONENT_AREA = int(os.environ.get("WM_CROP_MIN_COMPONENT_AREA", "8"))
WM_CROP_BAND_HEIGHT = int(os.environ.get("WM_CROP_BAND_HEIGHT", "220"))
WM_SHORT_STRIP_SCALE = int(os.environ.get("WM_SHORT_STRIP_SCALE", "3"))
WM_DYNAMIC_MAX_CANDIDATES = int(os.environ.get("WM_DYNAMIC_MAX_CANDIDATES", "20"))
WM_DYNAMIC_CROP_PAD = int(os.environ.get("WM_DYNAMIC_CROP_PAD", "28"))
WM_DYNAMIC_MAX_CROP_SIDE = int(os.environ.get("WM_DYNAMIC_MAX_CROP_SIDE", "960"))
WM_DYNAMIC_MIN_COMPONENT_AREA = int(os.environ.get("WM_DYNAMIC_MIN_COMPONENT_AREA", "6"))
WM_DYNAMIC_MIN_CLUSTER_AREA = int(os.environ.get("WM_DYNAMIC_MIN_CLUSTER_AREA", "30"))
WM_DYNAMIC_COLOR_DELTA = int(os.environ.get("WM_DYNAMIC_COLOR_DELTA", "42"))
WM_DYNAMIC_HUE_DELTA = int(os.environ.get("WM_DYNAMIC_HUE_DELTA", "9"))
WM_DYNAMIC_S_DELTA = int(os.environ.get("WM_DYNAMIC_S_DELTA", "58"))
WM_DYNAMIC_V_DELTA = int(os.environ.get("WM_DYNAMIC_V_DELTA", "70"))
WM_DYNAMIC_OUTLINE_HUE_DELTA = int(os.environ.get("WM_DYNAMIC_OUTLINE_HUE_DELTA", "14"))
WM_DYNAMIC_OUTLINE_S_DELTA = int(os.environ.get("WM_DYNAMIC_OUTLINE_S_DELTA", "78"))
WM_DYNAMIC_OUTLINE_V_DELTA = int(os.environ.get("WM_DYNAMIC_OUTLINE_V_DELTA", "108"))
WM_DYNAMIC_OUTLINE_BIAS = int(os.environ.get("WM_DYNAMIC_OUTLINE_BIAS", "26"))
WM_DYNAMIC_COMPONENT_MIN_PIXELS = int(os.environ.get("WM_DYNAMIC_COMPONENT_MIN_PIXELS", "10"))
WM_DYNAMIC_MAX_PALETTE = int(os.environ.get("WM_DYNAMIC_MAX_PALETTE", "4"))

# remove_text_in_boxes: glyph-coverage window for using residual mask vs forced quad inpaint
_MIN_GLYPH_FRAC = float(os.environ.get("WM_MIN_GLYPH_FRAC", "0.04"))   # too low  → residual missed strokes
_MAX_GLYPH_FRAC = float(os.environ.get("WM_MAX_GLYPH_FRAC", "0.82"))   # too high → masked background too

# find_same_color_watermark_boxes: recover watermark instances OCR could not read
WM_SAME_COLOR_HUE_DELTA = int(os.environ.get("WM_SAME_COLOR_HUE_DELTA", "10"))
WM_SAME_COLOR_MIN_AREA = int(os.environ.get("WM_SAME_COLOR_MIN_AREA", "24"))

# 选择 MI-GAN 而非 TELEA 的门槛(掩膜外圈环带的纹理丰富度)
WM_MIGAN_MIN_EDGE = float(os.environ.get("WM_MIGAN_MIN_EDGE", "0.06"))
WM_MIGAN_MIN_STD = float(os.environ.get("WM_MIGAN_MIN_STD", "28"))

_cv2 = None
_np = None
_import_err = None

try:
    import wm_inpaint_migan as _migan  # 深度修复后端;缺依赖时自动回退 TELEA
except Exception:
    _migan = None


def _ensure_cv2():
    global _cv2, _np, _import_err
    if _cv2 is not None or _import_err is not None:
        return _cv2 is not None
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        _cv2, _np = cv2, np
        return True
    except Exception as exc:  # cv2 未安装等
        _import_err = str(exc)
        return False


def _red_mask(hsv):
    """红色在 HSV 色相环两端(0-10 与 170-180)。返回 uint8 掩膜。"""
    lower1 = _np.array([0, WM_RED_S_MIN, WM_RED_V_MIN], dtype="uint8")
    upper1 = _np.array([10, 255, 255], dtype="uint8")
    lower2 = _np.array([170, WM_RED_S_MIN, WM_RED_V_MIN], dtype="uint8")
    upper2 = _np.array([180, 255, 255], dtype="uint8")
    m1 = _cv2.inRange(hsv, lower1, upper1)
    m2 = _cv2.inRange(hsv, lower2, upper2)
    return _cv2.bitwise_or(m1, m2)


def _promotional_color_mask(hsv, gray):
    """Loose full-image mask for colored promotional text, independent of position."""
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    red = (((hue <= 24) | (hue >= 166)) & (sat >= 18) & (val >= 85))
    purple = ((hue >= 105) & (hue <= 158) & (sat >= 14) & (val >= 80))
    orange = ((hue >= 8) & (hue <= 34) & (sat >= 28) & (val >= 95))
    pink = (((hue <= 8) | (hue >= 156)) & (sat >= 10) & (val >= 118))
    dark_colored = (sat >= 35) & (gray <= 150) & (val >= 45)
    return (red | purple | orange | pink | dark_colored).astype("uint8") * 255


def _edge_weak_promotional_components(hsv, bgr_img):
    h, w = hsv.shape[:2]
    b = bgr_img[:, :, 0].astype("int16")
    g = bgr_img[:, :, 1].astype("int16")
    r = bgr_img[:, :, 2].astype("int16")
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    top_h = min(h, max(80, int(h * 0.18)))
    bottom_h = min(h, max(80, int(h * 0.16)))
    band = _np.zeros((h, w), dtype="uint8")
    band[:top_h, :] = 255
    band[max(0, h - bottom_h):, :] = 255
    pale_warm = (
        (((hue <= 26) | (hue >= 160)) & (sat >= 5) & (val >= 150) & ((r - g) >= 5))
        | (((hue <= 18) | (hue >= 168)) & (sat >= 3) & (val >= 175) & ((r - b) >= 3))
        | (((r - g) >= 8) & (r >= 150) & (val >= 135))
    )
    mask = (pale_warm & (band > 0)).astype("uint8") * 255
    if _cv2.countNonZero(mask) == 0:
        return []
    mask = _cv2.medianBlur(mask, 3)
    mask = _cv2.dilate(mask, _cv2.getStructuringElement(_cv2.MORPH_RECT, (3, 3)), iterations=1)
    comps = _components_from_mask(mask, 4)
    filtered = []
    for x, y, bw, bh, area in comps:
        if area > 5200:
            continue
        if bh > max(72, int(h * 0.16)):
            continue
        if bw < 8 or bh < 3:
            continue
        density = area / max(1.0, float(bw * bh))
        if density >= 0.95:
            continue
        filtered.append((x, y, bw, bh, area))
    return filtered


def _edge_weak_candidate_clusters(hsv, bgr_img, w, h):
    components = _edge_weak_promotional_components(hsv, bgr_img)
    if not components:
        return []
    clusters = []
    for x, y, bw, bh, area in components:
        edge_dist = min(x, y, max(0, w - (x + bw)), max(0, h - (y + bh)))
        edge_bonus = 180 if edge_dist <= max(18, int(min(w, h) * 0.08)) else 80
        aspect = bw / max(1.0, float(bh))
        strip_bonus = 120 if aspect >= 1.8 else 40
        score = area * 1.6 + edge_bonus + strip_bonus
        clusters.append((score, area, x, y, x + bw, y + bh, 1))
    return clusters


def _watermark_seed_mask(hsv, bgr_img):
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    b = bgr_img[:, :, 0].astype("int16")
    g = bgr_img[:, :, 1].astype("int16")
    r = bgr_img[:, :, 2].astype("int16")
    delta = _np.max(bgr_img.astype("int16"), axis=2) - _np.min(bgr_img.astype("int16"), axis=2)
    warm = (((hue <= 24) | (hue >= 166) | ((hue >= 8) & (hue <= 34))) & (sat >= 18) & (val >= 80))
    purple = ((hue >= 105) & (hue <= 165) & (sat >= 18) & (val >= 78))
    green = ((hue >= 35) & (hue <= 95) & (sat >= 22) & (val >= 70))
    rgb_bias = (((r - g) >= 10) & (r >= 95)) | (((b - g) >= 10) & (b >= 95)) | (((g - r) >= 10) & (g >= 95))
    colored = (delta >= 20) & (val >= 65)
    return (warm | purple | green | (rgb_bias & colored)).astype("uint8") * 255


def _clip_box(x0, y0, x1, y1, w, h):
    return max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1))


def _encode_crop(img, box):
    x0, y0, x1, y1 = box
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    ch, cw = crop.shape[:2]
    if max(cw, ch) > WM_DYNAMIC_MAX_CROP_SIDE:
        ratio = float(WM_DYNAMIC_MAX_CROP_SIDE) / float(max(cw, ch))
        crop = _cv2.resize(
            crop,
            (max(1, int(cw * ratio)), max(1, int(ch * ratio))),
            interpolation=_cv2.INTER_AREA,
        )
    ok, enc = _cv2.imencode(".jpg", crop, [int(_cv2.IMWRITE_JPEG_QUALITY), 92])
    return enc.tobytes() if ok else None


def probe_subcrops(image_bytes, crop_box):
    """Generate smaller OCR probe crops from one candidate box."""
    if not _ensure_cv2():
        return []
    box = _parse_crop_box(crop_box)
    if not box:
        return []
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            return []
        h, w = img.shape[:2]
        x0, y0, x1, y1 = _clip_box(*box, w, h)
        bw, bh = x1 - x0, y1 - y0
        if bw <= 0 or bh <= 0:
            return []
        boxes = []
        if bw >= 260:
            step = max(80, int(bw * 0.34))
            win = max(140, int(bw * 0.46))
            cur = x0
            while cur < x1:
                boxes.append(_clip_box(cur, y0, min(x1, cur + win), y1, w, h))
                if cur + win >= x1:
                    break
                cur += step
        if bh >= 100:
            step = max(36, int(bh * 0.38))
            win = max(80, int(bh * 0.62))
            cur = y0
            while cur < y1:
                boxes.append(_clip_box(x0, cur, x1, min(y1, cur + win), w, h))
                if cur + win >= y1:
                    break
                cur += step
        if bw >= 220 and bh >= 80:
            mid_x = (x0 + x1) // 2
            mid_y = (y0 + y1) // 2
            boxes.extend([
                _clip_box(x0, y0, mid_x + 24, mid_y + 18, w, h),
                _clip_box(mid_x - 24, y0, x1, mid_y + 18, w, h),
                _clip_box(x0, mid_y - 18, mid_x + 24, y1, w, h),
                _clip_box(mid_x - 24, mid_y - 18, x1, y1, w, h),
            ])
        unique = []
        seen = set()
        for b in boxes:
            if b[2] - b[0] < 60 or b[3] - b[1] < 24:
                continue
            if b in seen or b == (x0, y0, x1, y1):
                continue
            seen.add(b)
            crop_bytes = _encode_crop(img, b)
            if not crop_bytes:
                continue
            unique.append({
                "crop_box": f"{b[0]},{b[1]},{b[2]},{b[3]}",
                "crop_bytes": crop_bytes,
                "crop_bytes_len": len(crop_bytes),
            })
        return unique
    except Exception:
        return []


def _components_from_mask(mask, min_area):
    num_labels, labels, comp_stats, _centroids = _cv2.connectedComponentsWithStats(mask, 8)
    comps = []
    for idx in range(1, num_labels):
        x, y, bw, bh, area = [int(v) for v in comp_stats[idx]]
        if area >= min_area:
            comps.append((x, y, bw, bh, area))
    return comps


def _cluster_components(components, w, h):
    if not components:
        return []
    centers = [(x + bw / 2.0, y + bh / 2.0) for x, y, bw, bh, _area in components]
    used = [False] * len(components)
    clusters = []
    x_gap = max(42, int(w * 0.08))
    y_gap = max(22, int(h * 0.035))
    for i, comp in enumerate(components):
        if used[i]:
            continue
        queue = [i]
        used[i] = True
        group = []
        while queue:
            cur = queue.pop()
            group.append(components[cur])
            cx, cy = centers[cur]
            for j, other in enumerate(components):
                if used[j]:
                    continue
                ox, oy = centers[j]
                if abs(ox - cx) <= x_gap and abs(oy - cy) <= y_gap:
                    used[j] = True
                    queue.append(j)
        area = sum(c[4] for c in group)
        if area < WM_DYNAMIC_MIN_CLUSTER_AREA:
            continue
        x0 = min(c[0] for c in group)
        y0 = min(c[1] for c in group)
        x1 = max(c[0] + c[2] for c in group)
        y1 = max(c[1] + c[3] for c in group)
        bw, bh = x1 - x0, y1 - y0
        if bw < 18 or bh < 8:
            continue
        if bw * bh > max(1, int(w * h * 0.42)):
            continue
        area_ratio = (bw * bh) / max(1.0, float(w * h))
        density = area / max(1.0, float(bw * bh))
        aspect = bw / max(1.0, float(bh))
        if len(group) <= 2 and area_ratio >= 0.08 and density >= 0.42:
            continue
        if len(group) == 1 and bw >= int(w * 0.48) and bh >= int(h * 0.16):
            continue
        if bw >= int(w * 0.72) and bh >= int(h * 0.28):
            continue
        edge_dist = min(x0, y0, max(0, w - x1), max(0, h - y1))
        edge_bonus = 120 if edge_dist <= max(18, int(min(w, h) * 0.06)) else 0
        strip_bonus = 0
        if 10 <= bh <= 120:
            strip_bonus += 90
        if 1.8 <= aspect <= 18:
            strip_bonus += 70
        if 0.01 <= density <= 0.65:
            strip_bonus += 50
        huge_penalty = 0
        if area_ratio > 0.12:
            huge_penalty += int(area_ratio * 3000)
        if bh > max(140, int(h * 0.18)):
            huge_penalty += 220
        score = area * 0.8 + len(group) * 45 + strip_bonus + edge_bonus - huge_penalty
        clusters.append((score, area, x0, y0, x1, y1, len(group)))
    clusters.sort(reverse=True)
    return clusters


def watermark_candidate_crops(image_bytes, image_key=None, max_candidates=None):
    """Return OCR crops for possible promotional watermarks anywhere in the image."""
    t0 = _time.perf_counter()
    base = {
        "image_key": image_key,
        "applied": False,
        "in_bytes": len(image_bytes) if image_bytes else 0,
        "dims": "0x0",
        "elapsed_ms": 0,
        "reason": "",
    }
    if not _ensure_cv2():
        base["reason"] = f"cv2_unavailable:{_import_err}"
        base["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], base
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            base["reason"] = "decode_failed"
            base["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return [], base
        h, w = img.shape[:2]
        base["dims"] = f"{w}x{h}"
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        gray = _cv2.cvtColor(img, _cv2.COLOR_BGR2GRAY)
        mask = _promotional_color_mask(hsv, gray)
        mask = _cv2.medianBlur(mask, 3)
        mask = _cv2.dilate(mask, _cv2.getStructuringElement(_cv2.MORPH_RECT, (3, 3)), iterations=1)
        comps = _components_from_mask(mask, WM_DYNAMIC_MIN_COMPONENT_AREA)
        clusters = _cluster_components(comps, w, h)
        weak_edge_clusters = _edge_weak_candidate_clusters(hsv, img, w, h)
        if weak_edge_clusters:
            clusters.extend(weak_edge_clusters)
            clusters.sort(reverse=True)
        limit = max(1, int(max_candidates or WM_DYNAMIC_MAX_CANDIDATES))
        pad = max(0, WM_DYNAMIC_CROP_PAD)
        crops = []
        seen = set()
        for rank, (_score, area, x0, y0, x1, y1, comp_count) in enumerate(clusters[:limit * 2], 1):
            box = _clip_box(x0 - pad, y0 - pad, x1 + pad, y1 + pad, w, h)
            if box in seen:
                continue
            seen.add(box)
            crop_bytes = _encode_crop(img, box)
            if not crop_bytes:
                continue
            crops.append({
                "crop_bytes": crop_bytes,
                "crop_box": f"{box[0]},{box[1]},{box[2]},{box[3]}",
                "rank": rank,
                "component_area": int(area),
                "component_count": int(comp_count),
                "crop_bytes_len": len(crop_bytes),
            })
            if len(crops) >= limit:
                break
        base.update({
            "applied": bool(crops),
            "candidate_count": len(crops),
            "component_count": len(comps),
            "reason": "dynamic_candidates" if crops else "no_dynamic_candidates",
            "elapsed_ms": int((_time.perf_counter() - t0) * 1000),
        })
        return crops, base
    except Exception as exc:
        base["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        base["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], base


def _dynamic_color_mask(hsv, bgr_img, base_mask, crop_box):
    x0, y0, x1, y1 = crop_box
    roi_mask = base_mask[y0:y1, x0:x1]
    if roi_mask.size == 0 or _cv2.countNonZero(roi_mask) == 0:
        return base_mask
    roi_hsv = hsv[y0:y1, x0:x1]
    roi_bgr = bgr_img[y0:y1, x0:x1]
    px_hsv = roi_hsv[roi_mask > 0]
    px_bgr = roi_bgr[roi_mask > 0]
    if len(px_hsv) == 0:
        return base_mask

    med_h, med_s, med_v = [int(v) for v in _np.median(px_hsv, axis=0)]
    med_bgr = _np.median(px_bgr.astype("int16"), axis=0).astype("int16")
    hue = hsv[:, :, 0].astype("int16")
    sat = hsv[:, :, 1].astype("int16")
    val = hsv[:, :, 2].astype("int16")
    hue_dist = _np.minimum(_np.abs(hue - med_h), 180 - _np.abs(hue - med_h))
    hsv_close = (
        (hue_dist <= WM_DYNAMIC_HUE_DELTA)
        & (_np.abs(sat - med_s) <= WM_DYNAMIC_S_DELTA)
        & (_np.abs(val - med_v) <= WM_DYNAMIC_V_DELTA)
    )
    bgr_delta = _np.max(_np.abs(bgr_img.astype("int16") - med_bgr), axis=2)
    bgr_close = bgr_delta <= WM_DYNAMIC_COLOR_DELTA
    local = _np.zeros(base_mask.shape, dtype="uint8")
    local[y0:y1, x0:x1] = 255
    expanded = ((hsv_close | bgr_close) & (local > 0)).astype("uint8") * 255
    return _cv2.bitwise_or(base_mask, expanded)


def _palette_entries_from_seed(hsv, bgr_img, seed_mask, crop_box):
    x0, y0, x1, y1 = crop_box
    roi_mask = seed_mask[y0:y1, x0:x1] > 0
    if not roi_mask.any():
        return []
    roi_hsv = hsv[y0:y1, x0:x1]
    roi_bgr = bgr_img[y0:y1, x0:x1]
    px_hsv = roi_hsv[roi_mask]
    px_bgr = roi_bgr[roi_mask]
    if px_hsv.size == 0 or px_bgr.size == 0:
        return []
    quant = (px_bgr.astype("int16") // 12).clip(0, 21)
    packed = (quant[:, 0] * 22 * 22) + (quant[:, 1] * 22) + quant[:, 2]
    values, counts = _np.unique(packed, return_counts=True)
    order = _np.argsort(counts)[::-1]
    entries = []
    for idx in order[: max(1, WM_DYNAMIC_MAX_PALETTE)]:
        packed_val = values[idx]
        cluster_mask = packed == packed_val
        cluster_hsv = px_hsv[cluster_mask]
        cluster_bgr = px_bgr[cluster_mask].astype("int16")
        if cluster_hsv.size == 0:
            continue
        entries.append({
            "h": int(_np.median(cluster_hsv[:, 0])),
            "s": int(_np.median(cluster_hsv[:, 1])),
            "v": int(_np.median(cluster_hsv[:, 2])),
            "bgr": _np.median(cluster_bgr, axis=0).astype("int16"),
            "count": int(cluster_hsv.shape[0]),
        })
    return entries


def _mask_from_palette(hsv, bgr_img, crop_box, palette_entries):
    x0, y0, x1, y1 = crop_box
    if not palette_entries:
        return _np.zeros(hsv.shape[:2], dtype="uint8")
    hue = hsv[:, :, 0].astype("int16")
    sat = hsv[:, :, 1].astype("int16")
    val = hsv[:, :, 2].astype("int16")
    bgr_int = bgr_img.astype("int16")
    local = _np.zeros(hsv.shape[:2], dtype="uint8")
    local[y0:y1, x0:x1] = 255
    combined = _np.zeros(hsv.shape[:2], dtype="uint8")
    for entry in palette_entries:
        med_h = int(entry["h"])
        med_s = int(entry["s"])
        med_v = int(entry["v"])
        med_bgr = entry["bgr"]
        hue_dist = _np.minimum(_np.abs(hue - med_h), 180 - _np.abs(hue - med_h))
        core_hsv = (
            (hue_dist <= WM_DYNAMIC_HUE_DELTA)
            & (_np.abs(sat - med_s) <= WM_DYNAMIC_S_DELTA)
            & (_np.abs(val - med_v) <= WM_DYNAMIC_V_DELTA)
        )
        outline_hsv = (
            (hue_dist <= WM_DYNAMIC_OUTLINE_HUE_DELTA)
            & (_np.abs(sat - med_s) <= WM_DYNAMIC_OUTLINE_S_DELTA)
            & (_np.abs(val - med_v) <= WM_DYNAMIC_OUTLINE_V_DELTA)
        )
        bgr_delta = _np.max(_np.abs(bgr_int - med_bgr), axis=2)
        core_bgr = bgr_delta <= WM_DYNAMIC_COLOR_DELTA
        outline_bgr = bgr_delta <= (WM_DYNAMIC_COLOR_DELTA + WM_DYNAMIC_OUTLINE_BIAS)
        candidate = ((core_hsv | core_bgr | (outline_hsv & outline_bgr)) & (local > 0)).astype("uint8") * 255
        combined = _cv2.bitwise_or(combined, candidate)
    return combined


def _component_mask_near_seed(candidate_mask, seed_mask, crop_box):
    x0, y0, x1, y1 = crop_box
    roi = candidate_mask[y0:y1, x0:x1]
    seed_roi = seed_mask[y0:y1, x0:x1]
    if roi.size == 0 or _cv2.countNonZero(roi) == 0:
        return _np.zeros(candidate_mask.shape, dtype="uint8")
    seed_points = _np.column_stack(_np.where(seed_roi > 0))
    if seed_points.size > 0:
        sy0 = int(seed_points[:, 0].min())
        sy1 = int(seed_points[:, 0].max()) + 1
        sx0 = int(seed_points[:, 1].min())
        sx1 = int(seed_points[:, 1].max()) + 1
        seed_bw = max(1, sx1 - sx0)
        seed_bh = max(1, sy1 - sy0)
        seed_pixels = int(seed_points.shape[0])
    else:
        seed_bw = max(1, x1 - x0)
        seed_bh = max(1, y1 - y0)
        seed_pixels = max(1, int(_cv2.countNonZero(seed_roi)))
    seed_kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (9, 9))
    seed_near = _cv2.dilate(seed_roi, seed_kernel, iterations=1)
    num_labels, labels, stats, _ = _cv2.connectedComponentsWithStats(roi, 8)
    kept = _np.zeros_like(roi)
    for idx in range(1, num_labels):
        _x, _y, _bw, _bh, area = [int(v) for v in stats[idx]]
        if area < WM_DYNAMIC_COMPONENT_MIN_PIXELS:
            continue
        if _bw > max(220, int(seed_bw * 3.5)):
            continue
        if _bh > max(90, int(seed_bh * 2.8)):
            continue
        if area > max(6000, int(seed_pixels * 5)):
            continue
        density = area / max(1.0, float(_bw * _bh))
        if density > 0.72:
            continue
        comp = labels == idx
        if _np.any(seed_near[comp] > 0):
            kept[comp] = 255
    if _cv2.countNonZero(kept) == 0 and _cv2.countNonZero(seed_roi) > 0:
        inv_seed = _cv2.threshold(seed_roi, 0, 255, _cv2.THRESH_BINARY_INV)[1]
        dist = _cv2.distanceTransform(inv_seed, _cv2.DIST_L2, 3)
        limit = float(max(18, min(46, int(max(seed_bw, seed_bh) * 0.18))))
        kept[(roi > 0) & (dist <= limit)] = 255
    full = _np.zeros(candidate_mask.shape, dtype="uint8")
    full[y0:y1, x0:x1] = kept
    return full


def _cleanup_upper_right_residuals(restored_img, crop_box):
    x0, y0, x1, y1 = crop_box
    if x1 <= x0 or y1 <= y0:
        return restored_img, 0
    roi = restored_img[y0:y1, x0:x1]
    if roi.size == 0:
        return restored_img, 0
    lab = _cv2.cvtColor(roi, _cv2.COLOR_BGR2LAB)
    b_chan, g_chan, r_chan = _cv2.split(roi)
    a_chan = lab[:, :, 1]
    weak = (
        (((r_chan.astype("int16") - g_chan.astype("int16")) >= 8) & (r_chan >= 70))
        | (((b_chan.astype("int16") - g_chan.astype("int16")) >= 8) & (b_chan >= 70))
        | (a_chan >= 150)
    ).astype("uint8") * 255
    h, w = weak.shape[:2]
    region = _np.zeros_like(weak)
    mid_x = max(0, int(w * 0.5))
    upper_y = min(h, max(1, int(h * 0.75)))
    region[:upper_y, mid_x:] = 255
    weak = _cv2.bitwise_and(weak, region)
    num_labels, labels, stats, _ = _cv2.connectedComponentsWithStats(weak, 8)
    keep = _np.zeros_like(weak)
    for idx in range(1, num_labels):
        cx, cy, bw, bh, area = [int(v) for v in stats[idx]]
        if 2 <= area <= 180:
            keep[labels == idx] = 255
    if _cv2.countNonZero(keep) == 0:
        return restored_img, 0
    keep = _cv2.dilate(keep, _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (5, 5)), iterations=1)
    out = restored_img.copy()
    out[y0:y1, x0:x1] = _cv2.inpaint(roi, keep, 3, _cv2.INPAINT_TELEA)
    return out, int(_cv2.countNonZero(keep))


def _cleanup_small_colored_residuals(restored_img, crop_box):
    x0, y0, x1, y1 = crop_box
    if x1 <= x0 or y1 <= y0:
        return restored_img, 0
    roi = restored_img[y0:y1, x0:x1]
    if roi.size == 0:
        return restored_img, 0
    hsv = _cv2.cvtColor(roi, _cv2.COLOR_BGR2HSV)
    b_chan, g_chan, r_chan = _cv2.split(roi)
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    weak = (
        ((((hue <= 26) | (hue >= 160)) & (sat >= 16) & (val >= 36)))
        | (((hue >= 95) & (hue <= 160) & (sat >= 16) & (val >= 28)))
        | (((r_chan.astype("int16") - g_chan.astype("int16")) >= 3) & (r_chan >= 38))
        | (((b_chan.astype("int16") - g_chan.astype("int16")) >= 3) & (b_chan >= 34))
    ).astype("uint8") * 255
    num_labels, labels, stats, _ = _cv2.connectedComponentsWithStats(weak, 8)
    keep = _np.zeros_like(weak)
    hot_boxes = []
    for idx in range(1, num_labels):
        cx, cy, bw, bh, area = [int(v) for v in stats[idx]]
        if not (2 <= area <= 260):
            continue
        if bw > max(44, int((x1 - x0) * 0.22)) or bh > max(26, int((y1 - y0) * 0.22)):
            continue
        density = area / max(1.0, float(bw * bh))
        if density >= 0.92:
            continue
        comp = labels == idx
        keep[comp] = 255
        comp_sat = float(sat[comp].mean()) if comp.any() else 0.0
        comp_red = float((r_chan[comp].astype("int16") - g_chan[comp].astype("int16")).mean()) if comp.any() else 0.0
        comp_blue = float((b_chan[comp].astype("int16") - g_chan[comp].astype("int16")).mean()) if comp.any() else 0.0
        if comp_sat >= 48 and max(comp_red, comp_blue) >= 10:
            hot_boxes.append((cx, cy, bw, bh, area))
    best_right = None
    roi_h, roi_w = weak.shape[:2]
    for idx in range(1, num_labels):
        cx, cy, bw, bh, area = [int(v) for v in stats[idx]]
        if not (2 <= area <= 1200):
            continue
        if cx + bw < int(roi_w * 0.52):
            continue
        if bw > max(54, int(roi_w * 0.26)) or bh > max(32, int(roi_h * 0.28)):
            continue
        score = (cx + bw) * 3 + area
        if best_right is None or score > best_right[0]:
            best_right = (score, cx, cy, bw, bh)
    if best_right is not None:
        _score, cx, cy, bw, bh = best_right
        ex0 = max(0, cx - 12)
        ey0 = max(0, cy - 8)
        ex1 = min(roi_w, cx + bw + 12)
        ey1 = min(roi_h, cy + bh + 8)
        keep[ey0:ey1, ex0:ex1] = 255
    for cx, cy, bw, bh, _area in hot_boxes:
        ex0 = max(0, cx - 14)
        ey0 = max(0, cy - 10)
        ex1 = min(roi_w, cx + bw + 14)
        ey1 = min(roi_h, cy + bh + 10)
        keep[ey0:ey1, ex0:ex1] = 255
    if _cv2.countNonZero(keep) == 0:
        return restored_img, 0
    keep = _cv2.dilate(keep, _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (7, 7)), iterations=1)
    out = restored_img.copy()
    cleaned_roi = _cv2.inpaint(roi, keep, 3, _cv2.INPAINT_TELEA)
    if hot_boxes:
        min_chan = _np.min(cleaned_roi, axis=2).astype("uint8")
        neutral = _cv2.cvtColor(min_chan, _cv2.COLOR_GRAY2BGR)
        for cx, cy, bw, bh, area in hot_boxes:
            if area > 40:
                continue
            ex0 = max(0, cx - 12)
            ey0 = max(0, cy - 8)
            ex1 = min(roi_w, cx + bw + 12)
            ey1 = min(roi_h, cy + bh + 8)
            cleaned_roi[ey0:ey1, ex0:ex1] = neutral[ey0:ey1, ex0:ex1]
    out[y0:y1, x0:x1] = cleaned_roi
    return out, int(_cv2.countNonZero(keep))


def _broad_residual_mask(hsv, bgr_img):
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    b = bgr_img[:, :, 0].astype("int16")
    g = bgr_img[:, :, 1].astype("int16")
    r = bgr_img[:, :, 2].astype("int16")
    delta = _np.max(bgr_img.astype("int16"), axis=2) - _np.min(bgr_img.astype("int16"), axis=2)
    red = (((r - g) >= 2) & (r >= 44)) | (((r - b) >= -2) & (sat >= 26) & (val >= 52) & ((hue <= 24) | (hue >= 166)))
    blue = (((b - g) >= 4) & (b >= 44)) | (((hue >= 95) & (hue <= 150)) & (sat >= 18) & (val >= 35))
    green = (((g - r) >= 6) & (g >= 52) & (sat >= 22))
    colored = (delta >= 14) & (val >= 34)
    return ((red | blue | green) & colored).astype("uint8") * 255


def remove_watermark_by_dynamic_color(image_bytes, crop_box, image_key=None, mode="auto", seed_box=None):
    """Remove a keyword-confirmed watermark by sampling its real color in the OCR crop."""
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key,
        "applied": False,
        "in_bytes": len(image_bytes) if image_bytes else 0,
        "out_bytes": 0,
        "dims": "0x0",
        "crop_box": crop_box or "",
        "mask_pixels": 0,
        "elapsed_ms": 0,
        "reason": "",
    }
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
    try:
        hard_mode = False
        base_mode = str(mode or "auto")
        if base_mode.endswith("_hard"):
            hard_mode = True
            base_mode = base_mode[:-5] or "auto"
        box = _parse_crop_box(crop_box)
        if not box:
            stats["reason"] = "invalid_crop_box"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        h, w = img.shape[:2]
        stats["dims"] = f"{w}x{h}"
        x0, y0, x1, y1 = _clip_box(*box, w, h)
        if x1 <= x0 or y1 <= y0:
            stats["reason"] = "empty_crop_box"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        gray = _cv2.cvtColor(img, _cv2.COLOR_BGR2GRAY)
        sx0, sy0, sx1, sy1 = x0, y0, x1, y1
        if seed_box:
            parsed_seed = _parse_crop_box(seed_box)
            if parsed_seed:
                sx0, sy0, sx1, sy1 = _clip_box(*parsed_seed, w, h)
                if sx1 <= sx0 or sy1 <= sy0:
                    sx0, sy0, sx1, sy1 = x0, y0, x1, y1
        full_color = _watermark_seed_mask(hsv, img)
        seed_mask = _np.zeros((h, w), dtype="uint8")
        seed_mask[sy0:sy1, sx0:sx1] = full_color[sy0:sy1, sx0:sx1]
        if _cv2.countNonZero(seed_mask) == 0:
            seed_mask[sy0:sy1, sx0:sx1] = _red_mask(hsv[sy0:sy1, sx0:sx1])
        seed_kernel_size = 7 if hard_mode else 5
        seed_kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (seed_kernel_size, seed_kernel_size))
        seed_mask = _cv2.morphologyEx(seed_mask, _cv2.MORPH_CLOSE, seed_kernel, iterations=1)
        compact_box = _clip_box(sx0 - 6, sy0 - 6, sx1 + 6, sy1 + 6, w, h)
        band_size = 15 if hard_mode else 11
        band_kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (band_size, band_size))
        band_mask = _cv2.dilate(seed_mask, band_kernel, iterations=1)
        lab = _cv2.cvtColor(img, _cv2.COLOR_BGR2LAB)
        b_chan, g_chan, r_chan = _cv2.split(img)
        a_chan = lab[:, :, 1]
        weak_residual = (
            (((r_chan.astype("int16") - g_chan.astype("int16")) >= (1 if hard_mode else 2)) & (r_chan >= (38 if hard_mode else 44)))
            | (((r_chan.astype("int16") - b_chan.astype("int16")) >= (-4 if hard_mode else -2)) & (a_chan >= (124 if hard_mode else 130)))
            | (((b_chan.astype("int16") - g_chan.astype("int16")) >= (2 if hard_mode else 4)) & (b_chan >= (34 if hard_mode else 40)))
        ).astype("uint8") * 255
        mask = _np.zeros((h, w), dtype="uint8")
        mask[(band_mask > 0) & (weak_residual > 0)] = 255
        mask = _component_mask_near_seed(mask, seed_mask, compact_box)
        palette_entries = _palette_entries_from_seed(hsv, img, seed_mask, (x0, y0, x1, y1))
        palette_mask = _dynamic_color_mask(hsv, img, seed_mask, (x0, y0, x1, y1))
        palette_mask = _cv2.bitwise_or(palette_mask, _mask_from_palette(hsv, img, (x0, y0, x1, y1), palette_entries))
        broad_mask = _broad_residual_mask(hsv, img)
        palette_mask = _cv2.bitwise_or(palette_mask, broad_mask)
        palette_mask = _component_mask_near_seed(palette_mask, seed_mask, (x0, y0, x1, y1))
        if hard_mode and _cv2.countNonZero(palette_mask) > 0:
            hard_kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (5, 5))
            palette_mask = _cv2.dilate(palette_mask, hard_kernel, iterations=1)
        if _cv2.countNonZero(mask) < 32:
            mask = palette_mask
        else:
            mask = _cv2.bitwise_or(mask, palette_mask)
        mask = _cv2.medianBlur(mask, 3)
        close_size = 7 if hard_mode else 5
        close_kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (close_size, close_size))
        mask = _cv2.morphologyEx(mask, _cv2.MORPH_CLOSE, close_kernel, iterations=1)
        strip_mask = mask.copy()
        dilate = max(2, min(5 if hard_mode else 4, WM_DILATE + (2 if hard_mode else 1)))
        kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (dilate * 2 + 1, dilate * 2 + 1))
        mask = _cv2.dilate(mask, kernel, iterations=1)
        mask_pixels = int(_cv2.countNonZero(mask))
        stats["mask_pixels"] = mask_pixels
        if mask_pixels < 8:
            stats["reason"] = "empty_mask"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        crop_gray = gray[y0:y1, x0:x1]
        dark_ratio = float((crop_gray <= 110).sum()) / float(max(1, crop_gray.size))
        use_strip = False
        if base_mode == "strip":
            use_strip = _cv2.countNonZero(strip_mask) > 0
        elif base_mode == "inpaint":
            use_strip = False
        else:
            use_strip = dark_ratio >= 0.16 and _cv2.countNonZero(strip_mask) > 0
        if use_strip:
            min_chan = _np.min(img, axis=2).astype("uint8")
            neutral = _cv2.cvtColor(min_chan, _cv2.COLOR_GRAY2BGR)
            restored = img.copy()
            restored[strip_mask > 0] = neutral[strip_mask > 0]
            reason = "dynamic_color_strip"
        else:
            radius = max(WM_INPAINT_RADIUS, 5 if hard_mode else 4)
            if (x1 - x0) >= 140 or (y1 - y0) >= 46:
                radius = max(radius, 6 if hard_mode else 5)
            restored = _cv2.inpaint(img, mask, radius, _cv2.INPAINT_TELEA)
            reason = "dynamic_color_inpaint_hard" if hard_mode else "dynamic_color_inpaint"
            restored, residual_pixels = _cleanup_upper_right_residuals(restored, (x0, y0, x1, y1))
            if residual_pixels > 0:
                stats["mask_pixels"] += residual_pixels
                reason += "+residual"
            if hard_mode:
                restored, tiny_pixels = _cleanup_small_colored_residuals(restored, (x0, y0, x1, y1))
                if tiny_pixels > 0:
                    stats["mask_pixels"] += tiny_pixels
                    reason += "+tiny"
        ok, enc = _cv2.imencode(".jpg", restored, [int(_cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            stats["reason"] = "encode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        out = enc.tobytes()
        stats["applied"] = True
        stats["out_bytes"] = len(out)
        stats["crop_box"] = f"{x0},{y0},{x1},{y1}"
        stats["reason"] = reason
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats


def wipe_box_full_rect(image_bytes, crop_box, image_key=None):
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key,
        "applied": False,
        "in_bytes": len(image_bytes) if image_bytes else 0,
        "out_bytes": 0,
        "dims": "0x0",
        "crop_box": crop_box or "",
        "mask_pixels": 0,
        "elapsed_ms": 0,
        "reason": "",
    }
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
    try:
        box = _parse_crop_box(crop_box)
        if not box:
            stats["reason"] = "invalid_crop_box"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        h, w = img.shape[:2]
        stats["dims"] = f"{w}x{h}"
        x0, y0, x1, y1 = _clip_box(*box, w, h)
        if x1 <= x0 or y1 <= y0:
            stats["reason"] = "empty_crop_box"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        mask = _np.zeros((h, w), dtype="uint8")
        mask[y0:y1, x0:x1] = 255
        restored = _cv2.inpaint(img, mask, 5, _cv2.INPAINT_TELEA)
        ok, enc = _cv2.imencode(".jpg", restored, [int(_cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            stats["reason"] = "encode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        out = enc.tobytes()
        stats["applied"] = True
        stats["out_bytes"] = len(out)
        stats["mask_pixels"] = int((y1 - y0) * (x1 - x0))
        stats["crop_box"] = f"{x0},{y0},{x1},{y1}"
        stats["reason"] = "full_rect_inpaint"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats


def normalize_keyword_text(value):
    text = str(value or "").lower()
    text = text.replace("：", ":").replace("ＩＤ", "id").replace("ｉｄ", "id")
    text = re.sub(r"[\s\r\n\t`'\"“”‘’·•,，。.!！?？:：;；/\\|_\-—~～\[\]【】()（）<>《》{}]+", "", text)
    return text


def keyword_hit(text, keywords):
    normalized = normalize_keyword_text(text)
    if not normalized:
        return None
    for kw in keywords or []:
        raw_kw = str(kw or "")
        if raw_kw.startswith("regex:"):
            pattern = raw_kw[6:]
            try:
                if re.search(pattern, str(text or ""), re.IGNORECASE):
                    return kw
            except re.error:
                pass
            continue
        nk = normalize_keyword_text(kw)
        if not nk:
            continue
        if len(nk) >= 4 and (nk in normalized or normalized in nk):
            return kw
        if len(nk) >= 2 and nk in normalized:
            return kw
    return None


def red_region_crop(image_bytes, image_key=None):
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key, "applied": False, "red_ratio": 0.0,
        "in_bytes": len(image_bytes) if image_bytes else 0, "crop_bytes": 0,
        "dims": "0x0", "crop_box": "", "elapsed_ms": 0, "reason": "",
    }
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return None, stats
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return None, stats
        h, w = img.shape[:2]
        stats["dims"] = f"{w}x{h}"
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        mask = _red_mask(hsv)
        red_pixels = _cv2.countNonZero(mask)
        red_ratio = float(red_pixels) / float(h * w) if h * w else 0.0
        stats["red_ratio"] = round(red_ratio, 5)
        if red_ratio < WM_RED_PROBE_MIN_RATIO:
            stats["reason"] = "below_threshold"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return None, stats
        num_labels, labels, comp_stats, _centroids = _cv2.connectedComponentsWithStats(mask, 8)
        components = []
        for idx in range(1, num_labels):
            x, y, bw, bh, area = [int(v) for v in comp_stats[idx]]
            if area >= WM_CROP_MIN_COMPONENT_AREA:
                components.append((x, y, bw, bh, area))
        if not components:
            stats["reason"] = "no_red_components"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return None, stats

        band_h = max(40, min(h, WM_CROP_BAND_HEIGHT))
        best_y0 = 0
        best_score = -1
        for x, y, bw, bh, area in components:
            cy = y + bh // 2
            y0_candidate = max(0, min(h - band_h, cy - band_h // 2))
            score = 0
            for _x, _y, _bw, _bh, _area in components:
                _cy = _y + _bh // 2
                if y0_candidate <= _cy <= y0_candidate + band_h:
                    score += _area
            if score > best_score:
                best_score = score
                best_y0 = y0_candidate
        band_y1 = min(h, best_y0 + band_h)
        selected = [
            comp for comp in components
            if best_y0 <= comp[1] + comp[3] // 2 <= band_y1
        ]
        if not selected:
            selected = components
        x = min(comp[0] for comp in selected)
        y = min(comp[1] for comp in selected)
        x_end = max(comp[0] + comp[2] for comp in selected)
        y_end = max(comp[1] + comp[3] for comp in selected)
        pad = max(0, WM_CROP_PAD)
        x0 = max(0, x - pad)
        y0 = max(0, y - pad)
        x1 = min(w, x_end + pad)
        y1 = min(h, y_end + pad)
        crop = img[y0:y1, x0:x1]
        ch, cw = crop.shape[:2]
        if max(cw, ch) > WM_CROP_MAX_SIDE:
            ratio = float(WM_CROP_MAX_SIDE) / float(max(cw, ch))
            crop = _cv2.resize(crop, (max(1, int(cw * ratio)), max(1, int(ch * ratio))), interpolation=_cv2.INTER_AREA)
        ok, enc = _cv2.imencode(".jpg", crop, [int(_cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            stats["reason"] = "encode_failed"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return None, stats
        out = enc.tobytes()
        stats["applied"] = True
        stats["crop_bytes"] = len(out)
        stats["crop_box"] = f"{x0},{y0},{x1},{y1}"
        stats["reason"] = f"component_band:{len(selected)}/{len(components)}"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return None, stats


def _parse_crop_box(crop_box):
    if not crop_box:
        return None
    try:
        parts = [int(float(x)) for x in str(crop_box).split(",")]
    except Exception:
        return None
    if len(parts) != 4:
        return None
    x0, y0, x1, y1 = parts
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def remove_red_watermark(image_bytes, image_key=None, min_ratio=None, crop_box=None, allow_large=False):
    """返回 (out_bytes, stats)。无红水印/不可用时原样返回。"""
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key, "applied": False, "red_ratio": 0.0,
        "in_bytes": len(image_bytes) if image_bytes else 0, "out_bytes": 0,
        "dims": "0x0", "elapsed_ms": 0, "reason": "",
    }
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        h, w = img.shape[:2]
        stats["dims"] = f"{w}x{h}"
        target_box = _parse_crop_box(crop_box)
        narrow_long = min(w, h) <= WM_MAX_W and (max(w, h) / max(1, min(w, h))) >= 3.5
        # 尺寸门控:宽大图(图表/研报/红标题)跳过,避免抹掉有效红色正文;
        # 窄长聊天截图允许处理,由上层红区关键词判断保护。
        if (w > WM_MAX_W or h > WM_MAX_H) and not narrow_long and not allow_large and not target_box:
            stats["reason"] = f"large_image_skip:{w}x{h}>{WM_MAX_W}x{WM_MAX_H}"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        if target_box:
            x0, y0, x1, y1 = target_box
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(w, x1), min(h, y1)
            if x1 <= x0 or y1 <= y0:
                stats["reason"] = "invalid_crop_box"
                stats["out_bytes"] = stats["in_bytes"]
                stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
                return image_bytes, stats
            roi_mask = _red_mask(hsv[y0:y1, x0:x1])
            mask = _np.zeros((h, w), dtype="uint8")
            mask[y0:y1, x0:x1] = roi_mask
            stats["crop_box"] = f"{x0},{y0},{x1},{y1}"
        else:
            mask = _red_mask(hsv)
        red_ratio = float(_cv2.countNonZero(mask)) / float(h * w) if h * w else 0.0
        stats["red_ratio"] = round(red_ratio, 5)

        # 廉价门控:红色占比太低 → 不处理,原样返回
        ratio_gate = WM_RED_MIN_RATIO if min_ratio is None else float(min_ratio)
        if red_ratio < ratio_gate:
            stats["reason"] = "below_threshold"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats

        if WM_DILATE > 0:
            kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (WM_DILATE * 2 + 1, WM_DILATE * 2 + 1))
            mask = _cv2.dilate(mask, kernel, iterations=1)
        restored = _cv2.inpaint(img, mask, WM_INPAINT_RADIUS, _cv2.INPAINT_TELEA)
        ok, enc = _cv2.imencode(".jpg", restored, [int(_cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            stats["reason"] = "encode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        out = enc.tobytes()
        stats["applied"] = True
        stats["reason"] = "inpainted_crop_box" if target_box else "inpainted"
        stats["out_bytes"] = len(out)
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats


def _glyph_mask_in_roi(roi, quad_mask=None, aggressive=False):
    """
    在 ROI 内提取"笔画掩膜",与颜色无关,因此支持任意形状/任意颜色的水印文字。

    原理:文字是叠在背景上的高频细结构。
    1) 用大核形态学 close/open 估计"没有文字时的背景"(close 抹掉暗字, open 抹掉亮字);
    2) 残差 = |ROI - 背景估计|,文字笔画残差大、平滑背景残差≈0;
    3) 对残差做 Otsu 自适应阈值 → 笔画掩膜。不依赖任何颜色先验。

    quad_mask: OCR 四点框栅格化掩膜(限制在真实文字多边形内,避免吃到框角的正文)。
    """
    h, w = roi.shape[:2]
    gray = _cv2.cvtColor(roi, _cv2.COLOR_BGR2GRAY)

    # 结构元尺寸按文字高度自适应:要大于笔画宽度、小于字高
    k = max(3, int(min(h, w) * 0.6) | 1)
    k = min(k, 31)
    kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (k, k))
    bg_dark = _cv2.morphologyEx(gray, _cv2.MORPH_CLOSE, kernel)   # 抹掉暗字
    bg_light = _cv2.morphologyEx(gray, _cv2.MORPH_OPEN, kernel)   # 抹掉亮字

    resid_dark = _cv2.absdiff(bg_dark, gray)   # 暗字残差
    resid_light = _cv2.absdiff(gray, bg_light)  # 亮字残差
    resid = _cv2.max(resid_dark, resid_light)

    # 彩色残差:水印常是彩字叠在灰底上,饱和度通道能补上灰度对比弱的部分
    hsv = _cv2.cvtColor(roi, _cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    bg_sat = _cv2.morphologyEx(sat, _cv2.MORPH_OPEN, kernel)
    resid_sat = _cv2.absdiff(sat, bg_sat)
    resid = _cv2.max(resid, resid_sat)

    resid = _cv2.GaussianBlur(resid, (3, 3), 0)
    nz = resid[resid > 0]
    if nz.size == 0:
        return _np.zeros((h, w), dtype="uint8")

    otsu_t, mask = _cv2.threshold(resid, 0, 255, _cv2.THRESH_BINARY + _cv2.THRESH_OTSU)
    floor_t = 8 if aggressive else 12
    if otsu_t < floor_t:
        mask = (resid >= floor_t).astype("uint8") * 255
    if aggressive:
        # 兜底再取一层更低阈值,吃掉抗锯齿/半透明边缘
        low = max(6, int(otsu_t * 0.5))
        mask = _cv2.bitwise_or(mask, (resid >= low).astype("uint8") * 255)

    if quad_mask is not None:
        mask = _cv2.bitwise_and(mask, quad_mask)

    # 连通笔画、去掉孤立噪点
    mask = _cv2.morphologyEx(mask, _cv2.MORPH_CLOSE,
                             _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
    num, labels, stats, _ = _cv2.connectedComponentsWithStats(mask, 8)
    kept = _np.zeros((h, w), dtype="uint8")
    min_area = 2 if aggressive else 3
    for idx in range(1, num):
        area = int(stats[idx][4])
        if area >= min_area:
            kept[labels == idx] = 255
    return kept


def _neighborhood_is_textured(img, mask, min_edge_density=None, min_std=None):
    """
    判断掩膜周边是否"有内容",用来决定修复引擎。

    只看掩膜外圈的环带(不含掩膜本身,那里是水印),统计边缘密度与灰度标准差:
      - 环带有明显结构(正文/人像/图表) → MI-GAN 能借上下文重建,效果好
      - 环带接近纯色(深色背景/大片留白) → MI-GAN 缺上下文会生成噪声伪影,
        改用 TELEA 平滑填充更干净
    """
    try:
        k = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (41, 41))
        ring = _cv2.subtract(_cv2.dilate(mask, k, iterations=1), mask)
        if _cv2.countNonZero(ring) < 200:
            return False
        gray = _cv2.cvtColor(img, _cv2.COLOR_BGR2GRAY)
        gx = _cv2.Sobel(gray, _cv2.CV_32F, 1, 0, ksize=3)
        gy = _cv2.Sobel(gray, _cv2.CV_32F, 0, 1, ksize=3)
        mag = _cv2.magnitude(gx, gy)
        sel = ring > 0
        edge_density = float((mag[sel] > 40).mean())
        std = float(gray[sel].std())
        thr_e = WM_MIGAN_MIN_EDGE if min_edge_density is None else float(min_edge_density)
        thr_s = WM_MIGAN_MIN_STD if min_std is None else float(min_std)
        return edge_density >= thr_e and std >= thr_s
    except Exception:
        return False


def remove_text_in_boxes(image_bytes, boxes, image_key=None, aggressive=True, pad=2,
                         glyph_refine=False):
    """
    删除 OCR 精准定位的水印文字框。

    boxes: [{"box":(x0,y0,x1,y1), "quad":[(x,y)×4] 可选, "crop_box":str 可选}, ...]
           由 wm_text_locate.locate_watermark_boxes() 给出(已通过严格关键词命中)。

    掩膜策略:**默认直接用 OCR 四点框(quad)整体作为掩膜**去 inpaint。

    为什么不再默认走"字形残差提取":
      残差法(_glyph_mask_in_roi)靠"文字是叠在平滑背景上的高频细结构"这个假设,
      在深色/低对比/背景本身就有密集文字的截图上,水印笔画和正文笔画的残差无法区分,
      结果只抹掉一部分像素、水印仍然清晰可读(实测同花顺深色行情截图即为此)。
      而 quad 是 OCR 给出的该行文字的精确外框——**水印的每一个像素都在 quad 内**,
      填满 quad 去 inpaint 是"必然抹掉"的唯一保证。
      不会误伤正文的依据是:进到这里的框都已通过 `_keyword_hit_strict` 关键词确认。

    glyph_refine=True 时才尝试残差法(仅用于"框比文字大很多、想少动背景"的场合),
    且只在覆盖率落在合理区间才采用,否则仍退回 quad。
    """
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key,
        "applied": False,
        "in_bytes": len(image_bytes) if image_bytes else 0,
        "out_bytes": 0,
        "dims": "0x0",
        "mask_pixels": 0,
        "box_count": 0,
        "elapsed_ms": 0,
        "reason": "",
    }
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
    if not boxes:
        stats["reason"] = "no_boxes"
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        h, w = img.shape[:2]
        stats["dims"] = f"{w}x{h}"

        full_mask = _np.zeros((h, w), dtype="uint8")
        grow = 3 if aggressive else 2
        grow_k = _cv2.getStructuringElement(
            _cv2.MORPH_ELLIPSE, (grow * 2 + 1, grow * 2 + 1)
        )
        used = 0
        forced = 0
        for entry in boxes:
            raw_box = entry.get("box") if isinstance(entry, dict) else entry
            if isinstance(raw_box, str):
                raw_box = _parse_crop_box(raw_box)
            if not raw_box or len(raw_box) != 4:
                continue
            x0, y0, x1, y1 = _clip_box(raw_box[0] - pad, raw_box[1] - pad,
                                       raw_box[2] + pad, raw_box[3] + pad, w, h)
            if x1 <= x0 or y1 <= y0:
                continue
            roi = img[y0:y1, x0:x1]
            if roi.size == 0:
                continue

            rh, rw = roi.shape[:2]
            quad = entry.get("quad") if isinstance(entry, dict) else None

            # ── 生成掩膜 ──────────────────────────────────────────────────────
            if quad and len(quad) >= 3:
                quad_mask = _np.zeros((rh, rw), dtype="uint8")
                pts = _np.array([[int(px) - x0, int(py) - y0] for px, py in quad], dtype="int32")
                _cv2.fillPoly(quad_mask, [pts], 255)
                quad_mask = _cv2.dilate(quad_mask, grow_k, iterations=1)
            else:
                quad_mask = _np.full((rh, rw), 255, dtype="uint8")

            quad_area = int(_cv2.countNonZero(quad_mask))
            if quad_area <= 0:
                continue

            sel = quad_mask  # 默认:直接用整框(最可靠)
            if glyph_refine:
                # 仅在 glyph_refine 模式下尝试残差法,仍有安全回退
                glyphs = _glyph_mask_in_roi(roi, quad_mask=quad_mask, aggressive=aggressive)
                frac = int(_cv2.countNonZero(glyphs)) / float(quad_area)
                if _MIN_GLYPH_FRAC <= frac <= _MAX_GLYPH_FRAC:
                    sel = _cv2.bitwise_and(_cv2.dilate(glyphs, grow_k, iterations=1), quad_mask)
                    forced += 1  # forced 在 glyph_refine 模式下表示"退回 quad 的框"
                    # 若 glyph 减少后 sel 为空也回退
                    if _cv2.countNonZero(sel) == 0:
                        sel = quad_mask
                # 覆盖率在窗口外直接用 quad

            if _cv2.countNonZero(sel) == 0:
                continue
            full_mask[y0:y1, x0:x1] = _cv2.bitwise_or(full_mask[y0:y1, x0:x1], sel)
            used += 1

        stats["box_count"] = used
        stats["glyph_refined_count"] = forced
        if used == 0 or _cv2.countNonZero(full_mask) == 0:
            stats["reason"] = "empty_mask"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats

        stats["mask_pixels"] = int(_cv2.countNonZero(full_mask))

        # 选择修复引擎:
        #   MI-GAN 是生成式修复,在"框周围有真实内容"(人像/正文/图表)时能重建出
        #   自然的背景,远胜 TELEA 的纯色外推(实测头像图从涂成红块变为完好)。
        #   但在"深色/单调纯色背景"上模型缺少上下文,会生成乱码状伪影,反而不如
        #   TELEA 的平滑填充(实测深色行情截图 MI-GAN 出现噪声纹理)。
        # 因此按框周边的纹理丰富度自动选:纹理足够 → MI-GAN,过于平坦 → TELEA。
        restored = None
        engine = "telea"
        if _migan is not None and _neighborhood_is_textured(img, full_mask):
            try:
                out_img, mg = _migan.inpaint(img, full_mask, image_key=image_key)
                if out_img is not None:
                    restored = out_img
                    engine = "migan"
                    stats["migan_patches"] = mg.get("patches")
                    stats["migan_ms"] = mg.get("elapsed_ms")
                else:
                    stats["migan_reason"] = mg.get("reason")
            except Exception as exc:
                stats["migan_reason"] = f"error:{type(exc).__name__}"
        if restored is None:
            restored = _cv2.inpaint(img, full_mask, 4, _cv2.INPAINT_TELEA)
        stats["inpaint_engine"] = engine

        ok, enc = _cv2.imencode(".jpg", restored, [int(_cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            stats["reason"] = "encode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        out = enc.tobytes()
        stats["applied"] = True
        stats["out_bytes"] = len(out)
        stats["reason"] = (("quad_inpaint" if not glyph_refine else "glyph_refine")
                           + f":{used}box:{engine}")
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats


def _sample_color_profile(img, boxes, pad=2):
    """从已确认的水印框内采样水印颜色(HSV 中位数 + BGR 中位数)。"""
    h, w = img.shape[:2]
    hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
    samples_hsv = []
    samples_bgr = []
    for entry in boxes:
        raw_box = entry.get("box") if isinstance(entry, dict) else entry
        if isinstance(raw_box, str):
            raw_box = _parse_crop_box(raw_box)
        if not raw_box or len(raw_box) != 4:
            continue
        x0, y0, x1, y1 = _clip_box(raw_box[0], raw_box[1], raw_box[2], raw_box[3], w, h)
        if x1 <= x0 or y1 <= y0:
            continue
        roi_hsv = hsv[y0:y1, x0:x1]
        roi_bgr = img[y0:y1, x0:x1]
        if roi_hsv.size == 0:
            continue
        # 只取"有彩度"的像素当水印色样本(排除灰底/黑白正文)
        sat = roi_hsv[:, :, 1]
        val = roi_hsv[:, :, 2]
        sel = (sat >= 60) & (val >= 60)
        if not sel.any():
            continue
        samples_hsv.append(roi_hsv[sel])
        samples_bgr.append(roi_bgr[sel])
    if not samples_hsv:
        return None
    all_hsv = _np.concatenate(samples_hsv, axis=0)
    all_bgr = _np.concatenate(samples_bgr, axis=0)
    # 用色相直方图找主色(水印色),避免被少量杂色拉偏
    hues = all_hsv[:, 0].astype("int32")
    hist = _np.bincount(hues, minlength=180)
    # 色相环上做环形平滑,取峰值
    smooth = _np.convolve(_np.concatenate([hist[-6:], hist, hist[:6]]),
                          _np.ones(7) / 7.0, mode="same")[6:-6]
    peak_h = int(_np.argmax(smooth))
    hue_dist = _np.minimum(_np.abs(hues - peak_h), 180 - _np.abs(hues - peak_h))
    near = hue_dist <= 12
    if not near.any():
        return None
    return {
        "h": peak_h,
        "s": int(_np.median(all_hsv[near][:, 1])),
        "v": int(_np.median(all_hsv[near][:, 2])),
        "bgr": _np.median(all_bgr[near].astype("int16"), axis=0).astype("int16"),
        "pixels": int(near.sum()),
    }


def find_same_color_watermark_boxes(image_bytes, confirmed_boxes, image_key=None,
                                    hue_delta=None, min_area=None, max_area_ratio=0.02):
    """
    用"已确认水印框"的颜色去全图搜同色文字团,补回 OCR 读不出的水印实例。

    为什么需要:
      RapidOCR 只能定位它"认得出"的文字。半透明彩字叠在密集正文上时 OCR 检不出,
      于是那处水印就漏掉了(实测同花顺深色图中部的 `加小植物微信 prp7878` 即如此)。
      但同一张图里的水印是**同一套颜色**,已确认框给了我们准确的颜色指纹,
      按颜色搜就能把 OCR 漏掉的同色实例找回来。

    安全约束(避免误伤同色正文):
      - 颜色必须贴近已确认水印的主色相(默认 ±10)。
      - 单个连通团面积上限 = 全图 max_area_ratio(默认 2%),排除大块同色内容。
      - 团必须"细长像文字"(宽高比/填充率约束),排除色块/图标/K线。
      - 与已确认框重叠的团跳过(已经会被处理)。
    返回与 locate_watermark_boxes 同结构的 box 列表,可直接喂 remove_text_in_boxes。
    """
    t0 = _time.perf_counter()
    stats = {"image_key": image_key, "applied": False, "found": 0,
             "elapsed_ms": 0, "reason": ""}
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        return [], stats
    if not confirmed_boxes:
        stats["reason"] = "no_confirmed_boxes"
        return [], stats
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            return [], stats
        h, w = img.shape[:2]
        profile = _sample_color_profile(img, confirmed_boxes)
        if not profile:
            stats["reason"] = "no_color_profile"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return [], stats

        hd = int(hue_delta if hue_delta is not None else WM_SAME_COLOR_HUE_DELTA)
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        hue = hsv[:, :, 0].astype("int16")
        sat = hsv[:, :, 1].astype("int16")
        val = hsv[:, :, 2].astype("int16")
        hue_dist = _np.minimum(_np.abs(hue - profile["h"]), 180 - _np.abs(hue - profile["h"]))
        # 饱和度/明度放宽(水印半透明后会变淡),但必须仍是"彩色"
        mask = (
            (hue_dist <= hd)
            & (sat >= max(35, profile["s"] - 70))
            & (val >= max(45, profile["v"] - 80))
        ).astype("uint8") * 255

        # 连接笔画成字/词,再找连通团
        mask = _cv2.morphologyEx(
            mask, _cv2.MORPH_CLOSE,
            _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (5, 5)), iterations=1)

        # 已确认框区域排除
        skip = _np.zeros((h, w), dtype="uint8")
        for entry in confirmed_boxes:
            rb = entry.get("box") if isinstance(entry, dict) else entry
            if isinstance(rb, str):
                rb = _parse_crop_box(rb)
            if not rb or len(rb) != 4:
                continue
            sx0, sy0, sx1, sy1 = _clip_box(rb[0] - 12, rb[1] - 12, rb[2] + 12, rb[3] + 12, w, h)
            skip[sy0:sy1, sx0:sx1] = 255

        min_a = int(min_area if min_area is not None else WM_SAME_COLOR_MIN_AREA)
        max_a = max(min_a * 4, int(w * h * float(max_area_ratio)))

        num, labels, cstats, _cent = _cv2.connectedComponentsWithStats(mask, 8)
        raw_comps = []
        for i in range(1, num):
            cx, cy, cw, ch, area = [int(v) for v in cstats[i]]
            if area < min_a or area > max_a:
                continue
            if ch < 6 or cw < 4:
                continue
            if ch > max(60, int(h * 0.06)):     # 太高不像一行水印字
                continue
            fill = area / float(max(1, cw * ch))
            if fill > 0.9:                       # 实心色块,不是文字
                continue
            # 跳过与已确认框重叠的
            if skip[cy:cy + ch, cx:cx + cw].any():
                continue
            raw_comps.append((cx, cy, cw, ch, area))
        if not raw_comps:
            stats["reason"] = "no_same_color_components"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return [], stats

        # 把同一行的字符团聚成一个框(水印是一行文字)
        clusters = _cluster_components(raw_comps, w, h)
        boxes = []
        for _score, area, bx0, by0, bx1, by1, ccount in clusters:
            bw, bh = bx1 - bx0, by1 - by0
            if bw < 18 or bh < 8:
                continue
            if bw * bh > max_a * 6:
                continue
            if skip[by0:by1, bx0:bx1].any():
                continue
            # 至少两个字符团才算一行文字,减少单点噪声误伤
            if ccount < 2 and area < min_a * 3:
                continue
            fx0, fy0, fx1, fy1 = _clip_box(bx0 - 3, by0 - 3, bx1 + 3, by1 + 3, w, h)
            boxes.append({
                "box": (fx0, fy0, fx1, fy1),
                "quad": [(fx0, fy0), (fx1, fy0), (fx1, fy1), (fx0, fy1)],
                "text": "",
                "keyword": "same_color_as_confirmed",
                "score": 0.0,
                "crop_box": f"{fx0},{fy0},{fx1},{fy1}",
                "source": "color_match",
            })
        stats.update({
            "applied": bool(boxes),
            "found": len(boxes),
            "color": f"h{profile['h']}s{profile['s']}v{profile['v']}",
            "reason": "color_matched" if boxes else "no_color_clusters",
            "elapsed_ms": int((_time.perf_counter() - t0) * 1000),
        })
        return boxes, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], stats


def expand_box_to_color_extent(image_bytes, box, ref_boxes, image_key=None,
                               hue_delta=None, max_grow=90):
    """
    把"已确认的水印框"沿水印颜色的连通范围向外扩,直到色团结束。

    为什么需要:颜色候选框来自连通团聚类,常常只框住水印的一部分
    (实测 `加小植物微信：prp7878` 只框到 `加小植物微角4%rp7`,
     尾部 `878` 落在框外,inpaint 后仍清晰可读)。
    这里以确认框为种子,把紧邻的同色像素一并纳入,保证整条水印被覆盖。
    """
    if not _ensure_cv2():
        return box
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            return box
        h, w = img.shape[:2]
        profile = _sample_color_profile(img, ref_boxes or [{"box": box}])
        if not profile:
            return box
        hd = int(hue_delta if hue_delta is not None else WM_SAME_COLOR_HUE_DELTA) + 4
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        hue = hsv[:, :, 0].astype("int16")
        sat = hsv[:, :, 1].astype("int16")
        val = hsv[:, :, 2].astype("int16")
        hue_dist = _np.minimum(_np.abs(hue - profile["h"]), 180 - _np.abs(hue - profile["h"]))
        mask = (
            (hue_dist <= hd)
            & (sat >= max(30, profile["s"] - 80))
            & (val >= max(40, profile["v"] - 90))
        ).astype("uint8") * 255
        # 横向连接同一行的字符(水印是一行),再取包含种子的连通域
        mask = _cv2.morphologyEx(
            mask, _cv2.MORPH_CLOSE,
            _cv2.getStructuringElement(_cv2.MORPH_RECT, (25, 5)), iterations=1)

        x0, y0, x1, y1 = _clip_box(box[0], box[1], box[2], box[3], w, h)
        if x1 <= x0 or y1 <= y0:
            return box
        num, labels, cstats, _c = _cv2.connectedComponentsWithStats(mask, 8)
        seed_labels = set(_np.unique(labels[y0:y1, x0:x1]).tolist()) - {0}
        nx0, ny0, nx1, ny1 = x0, y0, x1, y1
        for lb in seed_labels:
            cx, cy, cw, ch, area = [int(v) for v in cstats[lb]]
            # 只接受"高度像一行文字"的连通域,避免顺着大色块蔓延
            if ch > max(70, int(h * 0.05)):
                continue
            if area > int(w * h * 0.03):
                continue
            nx0 = min(nx0, max(x0 - max_grow, cx))
            ny0 = min(ny0, max(y0 - max_grow // 2, cy))
            nx1 = max(nx1, min(x1 + max_grow, cx + cw))
            ny1 = max(ny1, min(y1 + max_grow // 2, cy + ch))
        return _clip_box(nx0 - 2, ny0 - 2, nx1 + 2, ny1 + 2, w, h)
    except Exception:
        return box


def prepare_short_text_strip(image_bytes, image_key=None, scale=None):
    """Preprocess tiny text strips where a red watermark overlaps black text."""
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key, "applied": False,
        "in_bytes": len(image_bytes) if image_bytes else 0, "out_bytes": 0,
        "dims": "0x0", "elapsed_ms": 0, "reason": "",
    }
    if not _ensure_cv2():
        stats["reason"] = f"cv2_unavailable:{_import_err}"
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
    try:
        buf = _np.frombuffer(image_bytes, dtype="uint8")
        img = _cv2.imdecode(buf, _cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        h, w = img.shape[:2]
        stats["dims"] = f"{w}x{h}"
        gray = _np.min(img, axis=2).astype("uint8")
        gray = _cv2.normalize(gray, None, 0, 255, _cv2.NORM_MINMAX)
        out = _cv2.cvtColor(gray, _cv2.COLOR_GRAY2BGR)
        resize_scale = max(1, int(scale or WM_SHORT_STRIP_SCALE))
        if resize_scale > 1:
            out = _cv2.resize(
                out,
                (max(1, w * resize_scale), max(1, h * resize_scale)),
                interpolation=_cv2.INTER_CUBIC,
            )
        ok, enc = _cv2.imencode(".jpg", out, [int(_cv2.IMWRITE_JPEG_QUALITY), 95])
        if not ok:
            stats["reason"] = "encode_failed"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        result = enc.tobytes()
        stats["applied"] = True
        stats["out_bytes"] = len(result)
        stats["reason"] = f"min_channel_x{resize_scale}"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return result, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
