"""
wm_pipeline.py - 去水印总编排:OCR 定位 + 同色补漏 + 框外扩 + 迭代收敛。

单独成文件的原因:定位(wm_text_locate)和像素操作(wm_remove)各自职责单一,
"怎么组合、迭代几轮、什么时候停"是策略层,放这里,便于调参与测试。

对外只需一个入口:
    remove_watermarks(image_bytes, keywords, image_key=None) -> (out_bytes, stats)

流程(每轮):
 1. wm_text_locate.locate_watermark_boxes  —— 整图 OCR,严格关键词命中
 2. wm_remove.find_same_color_watermark_boxes —— 用已确认框的颜色搜全图同色团,
    补回 OCR 读不出的水印实例(半透明彩字叠在密集正文上时整图 OCR 检不出)
 3. wm_text_locate.confirm_boxes_by_crop_ocr —— 颜色候选逐个裁剪放大再 OCR,
    模糊匹配确认含关键词才保留。这一步是防误伤正文的关键门控
    (行情红涨幅数字裁出来 OCR 读空/读出数字,不会命中关键词)
 4. wm_remove.expand_box_to_color_extent —— 把确认框沿同色连通范围外扩,
    避免只抹掉半条水印(尾部 `878` 残留就是没做这步)
 5. wm_remove.remove_text_in_boxes —— 用四点框整体作掩膜 inpaint
 6. 若本轮有去除,拿输出再跑一轮,直到不再有新命中或到达 WM_MAX_ROUNDS

为什么要迭代:抹掉一处后,原本被压住/相邻的另一处水印可能才被 OCR 读出;
且外扩后的重叠框合并会改变后续检测结果。实测 2-3 轮收敛。
"""
import os
import time as _time

import wm_remove
import wm_text_locate as _locate

WM_MAX_ROUNDS = int(os.environ.get("WM_MAX_ROUNDS", "3"))
WM_COLOR_RECOVERY = os.environ.get("WM_COLOR_RECOVERY", "1") not in ("0", "false", "False", "")


def _dedupe_boxes(boxes, iou_thresh=0.55):
    """合并高度重叠的框,避免同一处水印被反复 inpaint。"""
    out = []
    for b in sorted(boxes, key=lambda e: -( (e["box"][2]-e["box"][0]) * (e["box"][3]-e["box"][1]) )):
        bx = b["box"]
        dup = False
        for kept in out:
            kx = kept["box"]
            ix0, iy0 = max(bx[0], kx[0]), max(bx[1], kx[1])
            ix1, iy1 = min(bx[2], kx[2]), min(bx[3], kx[3])
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inter = (ix1 - ix0) * (iy1 - iy0)
            area_b = max(1, (bx[2]-bx[0]) * (bx[3]-bx[1]))
            if inter / float(area_b) >= iou_thresh:
                dup = True
                break
        if not dup:
            out.append(b)
    return out


def _collect_boxes(image_bytes, keywords, image_key=None, color_recovery=True):
    """跑一轮定位:OCR 命中 + (颜色补漏 → crop-OCR 确认 → 外扩)。"""
    info = {"ocr_hits": 0, "color_cand": 0, "color_confirmed": 0,
            "ocr_ms": 0, "color_ms": 0, "confirm_ms": 0}
    boxes, ls = _locate.locate_watermark_boxes(image_bytes, keywords, image_key=image_key)
    info["ocr_hits"] = len(boxes)
    info["ocr_ms"] = ls.get("elapsed_ms") or 0
    if not boxes:
        return [], info

    if color_recovery and WM_COLOR_RECOVERY:
        cand, cs = wm_remove.find_same_color_watermark_boxes(
            image_bytes, boxes, image_key=image_key)
        info["color_cand"] = cs.get("found") or 0
        info["color_ms"] = cs.get("elapsed_ms") or 0
        if cand:
            conf, cf = _locate.confirm_boxes_by_crop_ocr(image_bytes, cand, keywords)
            info["color_confirmed"] = cf.get("confirmed") or 0
            info["confirm_ms"] = cf.get("elapsed_ms") or 0
            # 确认框沿同色范围外扩,保证整条水印被覆盖
            for c in conf:
                grown = wm_remove.expand_box_to_color_extent(
                    image_bytes, c["box"], boxes, image_key=image_key)
                if grown:
                    c["box"] = tuple(grown)
                    c["quad"] = [(grown[0], grown[1]), (grown[2], grown[1]),
                                 (grown[2], grown[3]), (grown[0], grown[3])]
                    c["crop_box"] = f"{grown[0]},{grown[1]},{grown[2]},{grown[3]}"
            boxes = boxes + conf

    # OCR 命中的框也外扩:整图 OCR 的框常常截断尾部数字
    ref = [b for b in boxes]
    for b in boxes:
        grown = wm_remove.expand_box_to_color_extent(
            image_bytes, b["box"], ref, image_key=image_key)
        if grown:
            b["box"] = tuple(grown)
            b["quad"] = [(grown[0], grown[1]), (grown[2], grown[1]),
                         (grown[2], grown[3]), (grown[0], grown[3])]
            b["crop_box"] = f"{grown[0]},{grown[1]},{grown[2]},{grown[3]}"

    return _dedupe_boxes(boxes), info


def remove_watermarks(image_bytes, keywords, image_key=None, max_rounds=None,
                      color_recovery=True):
    """
    去除图中所有引流水印。返回 (out_bytes, stats)。

    无水印/不可用时原样返回,stats["applied"]=False。绝不抛异常。
    """
    t0 = _time.perf_counter()
    stats = {
        "image_key": image_key,
        "applied": False,
        "rounds": 0,
        "total_boxes": 0,
        "mask_pixels": 0,
        "in_bytes": len(image_bytes) if image_bytes else 0,
        "out_bytes": 0,
        "elapsed_ms": 0,
        "reason": "",
        "per_round": [],
    }
    rounds = int(max_rounds if max_rounds is not None else WM_MAX_ROUNDS)
    cur = image_bytes
    try:
        for r in range(max(1, rounds)):
            boxes, info = _collect_boxes(cur, keywords, image_key=image_key,
                                         color_recovery=color_recovery)
            if not boxes:
                stats["per_round"].append(dict(info, removed=0, round=r + 1))
                break
            out, rs = wm_remove.remove_text_in_boxes(cur, boxes, image_key=image_key)
            applied = bool(rs.get("applied")) and out != cur
            stats["per_round"].append(dict(
                info, round=r + 1, removed=len(boxes) if applied else 0,
                mask_pixels=rs.get("mask_pixels") or 0, remove_reason=rs.get("reason")))
            if not applied:
                break
            cur = out
            stats["rounds"] = r + 1
            stats["total_boxes"] += len(boxes)
            stats["mask_pixels"] += int(rs.get("mask_pixels") or 0)
            stats["applied"] = True

        stats["out_bytes"] = len(cur)
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        stats["reason"] = (f"removed:{stats['total_boxes']}box/{stats['rounds']}round"
                           if stats["applied"] else "no_watermark")
        return cur, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["out_bytes"] = len(image_bytes) if image_bytes else 0
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return image_bytes, stats
