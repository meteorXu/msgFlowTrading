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

_cv2 = None
_np = None
_import_err = None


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
