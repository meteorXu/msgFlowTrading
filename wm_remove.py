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
  WM_RED_S_MIN       红色饱和度下限(默认 80)
  WM_RED_V_MIN       红色明度下限(默认 80)
  WM_INPAINT_RADIUS  inpaint 半径(默认 3)
  WM_DILATE          掩膜膨胀像素(默认 2)
"""
import os
import time as _time

WM_RED_MIN_RATIO = float(os.environ.get("WM_RED_MIN_RATIO", "0.0006"))
WM_RED_S_MIN = int(os.environ.get("WM_RED_S_MIN", "80"))
WM_RED_V_MIN = int(os.environ.get("WM_RED_V_MIN", "80"))
WM_INPAINT_RADIUS = int(os.environ.get("WM_INPAINT_RADIUS", "3"))
WM_DILATE = int(os.environ.get("WM_DILATE", "2"))
# 尺寸门控:只对"小聊天截图"去水印(红=水印盖文字)。大图(图表/研报/红标题/个股名)
# 的红多是有效正文,去掉会毁数据,故跳过。实测断层:聊天图 ≤496×267,内容图 ≥643×427。
WM_MAX_W = int(os.environ.get("WM_MAX_W", "560"))
WM_MAX_H = int(os.environ.get("WM_MAX_H", "360"))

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


def remove_red_watermark(image_bytes, image_key=None):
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
        # 尺寸门控:大图(图表/研报/红标题)跳过,避免抹掉有效红色正文
        if w > WM_MAX_W or h > WM_MAX_H:
            stats["reason"] = f"large_image_skip:{w}x{h}>{WM_MAX_W}x{WM_MAX_H}"
            stats["out_bytes"] = stats["in_bytes"]
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return image_bytes, stats
        hsv = _cv2.cvtColor(img, _cv2.COLOR_BGR2HSV)
        mask = _red_mask(hsv)
        red_ratio = float(_cv2.countNonZero(mask)) / float(h * w) if h * w else 0.0
        stats["red_ratio"] = round(red_ratio, 5)

        # 廉价门控:红色占比太低 → 不处理,原样返回
        if red_ratio < WM_RED_MIN_RATIO:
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
        stats["reason"] = "inpainted"
        stats["out_bytes"] = len(out)
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = stats["in_bytes"]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
