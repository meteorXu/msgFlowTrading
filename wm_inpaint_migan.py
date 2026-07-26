"""
wm_inpaint_migan.py - MI-GAN 深度修复后端(替代 OpenCV TELEA)。

为什么需要:
  cv2.INPAINT_TELEA 只能用邻域像素外推。水印框内除了水印还有被压住的正文/人像/K线,
  TELEA 会把整框糊成一片纯色——实测全池 110/111 张出现结构损伤
  (struct_loss 0.7~0.99),人像被涂成红块、正文被削掉。
  MI-GAN 是生成式修复,能按语义重建被覆盖的内容。

模型: migan_traced.pt (TorchScript, 27MB, CPU 可跑)
  来源 https://github.com/Sanster/models/releases/download/migan/migan_traced.pt

推理约定(照搬 IOPaint 官方实现,自己猜会得到颜色反转的垃圾输出):
  - 输入 RGB, [0,1] 再映射到 [-1,1], CHW
  - mask: >120 视为洞, 归一化到 [0,1]
  - **拼接顺序 `cat([0.5 - mask, image*(1-mask)])`** —— mask 通道在前,
    且是 `0.5 - mask` 而不是 mask 本身。这是最反直觉、也最容易搞错的一步。
  - 输出 `*127.5 + 127.5` 反归一化, RGB -> BGR
  - 只把洞内像素贴回原图,洞外保持原样(模型输出洞外也会有轻微漂移)

大图策略:
  模型固定 512×512。整图缩放会把水印细节压没,所以按"框 + margin"裁剪局部,
  在局部上推理再贴回。多个框逐个处理。

环境变量:
  WM_MIGAN=1            启用(默认 1;设 0 强制回退 TELEA)
  WM_MIGAN_MODEL        模型路径(默认 models/migan_traced.pt)
  WM_MIGAN_MARGIN       裁剪时框外扩的余量像素(默认 96,给模型上下文)
  WM_MIGAN_THREADS      torch 线程数(默认 0 = 不设置,用 torch 默认)
"""
import os
import threading
import time as _time
from pathlib import Path

WM_MIGAN = os.environ.get("WM_MIGAN", "1") not in ("0", "false", "False", "")
WM_MIGAN_MODEL = os.environ.get(
    "WM_MIGAN_MODEL", str(Path(__file__).parent / "models" / "migan_traced.pt"))
WM_MIGAN_MARGIN = int(os.environ.get("WM_MIGAN_MARGIN", "96"))
WM_MIGAN_THREADS = int(os.environ.get("WM_MIGAN_THREADS", "0"))

_SIZE = 512  # 模型固定输入边长

_model = None
_model_err = None
_load_lock = threading.Lock()
_infer_lock = threading.Lock()  # TorchScript 模块非线程安全,worker 是多线程


def _ensure_model():
    global _model, _model_err
    if _model is not None:
        return _model
    if _model_err is not None:
        return None
    with _load_lock:
        if _model is not None:
            return _model
        if _model_err is not None:
            return None
        try:
            import torch  # type: ignore
            if not os.path.exists(WM_MIGAN_MODEL):
                _model_err = f"model_not_found:{WM_MIGAN_MODEL}"
                return None
            if WM_MIGAN_THREADS > 0:
                torch.set_num_threads(WM_MIGAN_THREADS)
            _model = torch.jit.load(WM_MIGAN_MODEL, map_location="cpu").eval()
            return _model
        except Exception as exc:
            _model_err = f"{type(exc).__name__}:{exc}"[:200]
            return None


def available():
    return bool(WM_MIGAN) and _ensure_model() is not None


def model_error():
    return _model_err


def _forward_512(bgr_512, mask_512):
    """在 512x512 上跑一次修复。输入 BGR uint8 + mask uint8(255=洞),返回 BGR uint8。"""
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    import torch  # type: ignore

    model = _ensure_model()
    if model is None:
        return None

    rgb = cv2.cvtColor(bgr_512, cv2.COLOR_BGR2RGB)
    image = rgb.transpose(2, 0, 1).astype("float32") / 255.0
    image = image * 2 - 1
    mk = ((mask_512 > 120) * 255).astype("float32")[None, ...] / 255.0

    image_t = torch.from_numpy(image).unsqueeze(0)
    mask_t = torch.from_numpy(mk).unsqueeze(0)
    erased = image_t * (1 - mask_t)
    # 关键:mask 通道在前,且是 0.5-mask。顺序/形式错了会输出颜色反转的垃圾。
    inp = torch.cat([0.5 - mask_t, erased], dim=1)

    with _infer_lock:
        with torch.no_grad():
            out = model(inp)

    o = (out.permute(0, 2, 3, 1) * 127.5 + 127.5).round().clamp(0, 255)
    o = o.to(torch.uint8)[0].numpy()
    return cv2.cvtColor(o, cv2.COLOR_RGB2BGR)


def _mask_boxes(mask, min_area=12):
    """把掩膜拆成若干外接框,逐框局部修复(整图缩放会丢细节)。"""
    import cv2  # type: ignore
    num, labels, stats, _ = cv2.connectedComponentsWithStats(
        (mask > 0).astype("uint8"), 8)
    boxes = []
    for i in range(1, num):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if area >= min_area:
            boxes.append((x, y, x + w, y + h))
    return boxes


def _merge_boxes(boxes, gap=40):
    """合并相近的框,减少推理次数。"""
    if not boxes:
        return []
    merged = list(boxes)
    changed = True
    while changed:
        changed = False
        out = []
        while merged:
            a = merged.pop()
            hit = None
            for idx, b in enumerate(out):
                if (a[0] <= b[2] + gap and b[0] <= a[2] + gap
                        and a[1] <= b[3] + gap and b[1] <= a[3] + gap):
                    hit = idx
                    break
            if hit is None:
                out.append(a)
            else:
                b = out[hit]
                out[hit] = (min(a[0], b[0]), min(a[1], b[1]),
                            max(a[2], b[2]), max(a[3], b[3]))
                changed = True
        merged = out
    return merged


def inpaint(image_bgr, mask, image_key=None):
    """
    用 MI-GAN 修复 mask 标记的区域。

    image_bgr: HxWx3 uint8 BGR
    mask:      HxW uint8, >0 表示要修复的像素
    返回 (restored_bgr, stats)。模型不可用时返回 (None, stats),调用方自行回退。
    """
    t0 = _time.perf_counter()
    stats = {"image_key": image_key, "applied": False, "patches": 0,
             "elapsed_ms": 0, "reason": ""}
    if not WM_MIGAN:
        stats["reason"] = "disabled"
        return None, stats
    if _ensure_model() is None:
        stats["reason"] = f"model_unavailable:{_model_err}"
        return None, stats
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore

        h, w = image_bgr.shape[:2]
        boxes = _merge_boxes(_mask_boxes(mask))
        if not boxes:
            stats["reason"] = "empty_mask"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return None, stats

        out = image_bgr.copy()
        margin = max(8, WM_MIGAN_MARGIN)
        for (bx0, by0, bx1, by1) in boxes:
            # 取"框 + margin"的正方形窗口,给模型足够上下文
            cx, cy = (bx0 + bx1) // 2, (by0 + by1) // 2
            side = max(bx1 - bx0, by1 - by0) + margin * 2
            side = max(side, 64)
            x0 = max(0, min(w - 1, cx - side // 2))
            y0 = max(0, min(h - 1, cy - side // 2))
            x1 = min(w, x0 + side)
            y1 = min(h, y0 + side)
            x0 = max(0, x1 - side)
            y0 = max(0, y1 - side)
            if x1 <= x0 or y1 <= y0:
                continue

            patch = out[y0:y1, x0:x1]
            pmask = mask[y0:y1, x0:x1]
            if patch.size == 0 or int((pmask > 0).sum()) == 0:
                continue

            ph, pw = patch.shape[:2]
            patch_r = cv2.resize(patch, (_SIZE, _SIZE), interpolation=cv2.INTER_CUBIC)
            mask_r = cv2.resize(pmask, (_SIZE, _SIZE), interpolation=cv2.INTER_NEAREST)
            # 稍微膨胀,确保抗锯齿边缘也被重建
            mask_r = cv2.dilate(
                mask_r, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), 1)

            res = _forward_512(patch_r, mask_r)
            if res is None:
                continue
            res = cv2.resize(res, (pw, ph), interpolation=cv2.INTER_CUBIC)

            # 只贴回洞内像素:模型输出在洞外也会有轻微漂移,不能整块覆盖
            hole = pmask > 0
            patch_out = patch.copy()
            patch_out[hole] = res[hole]
            out[y0:y1, x0:x1] = patch_out
            stats["patches"] += 1

        stats["applied"] = stats["patches"] > 0
        stats["reason"] = f"migan:{stats['patches']}patch" if stats["applied"] else "no_patch"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return (out if stats["applied"] else None), stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return None, stats
