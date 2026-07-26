"""
wm_text_locate.py - 用本地 RapidOCR 精准定位水印文字框(供去水印使用)。

为什么需要:
- 原 `wm_remove.watermark_candidate_crops` 只靠 HSV 颜色聚类猜"哪里可能是水印",
  再花一次外部 OCR 调用去确认。对**非红色/淡色/描边/异形**水印命中率低,
  且候选框是颜色团的外包矩形,常常框歪(圈进正文或漏掉半行)。
- RapidOCR(onnxruntime, 纯本地)直接给出**每行文字的四点框 + 文本 + 置信度**,
  用关键词匹配即可确定"哪一行是水印",框天然贴合文字,与颜色无关。
  实测 590x2781 图 ~2-3s,无网络、无额度。

设计约束:
- **懒加载 + 全程容错**:没装 rapidocr / 模型加载失败 → 返回空,调用方继续走原颜色路,绝不阻断 OCR。
- 引擎实例**进程内单例**(模型加载 ~1s,不能每图重建),用锁保护(worker 是多线程 OCR)。
- 只返回"关键词命中"的框,不返回全部文字框——避免把正文当水印。

对外接口:
  locate_watermark_boxes(image_bytes, keywords, image_key=None) -> (boxes, stats)
    boxes: [{"box": (x0,y0,x1,y1), "text": str, "keyword": str, "score": float}, ...]
  available() -> bool

环境变量:
  WM_OCR_LOCATE            1 启用本地 OCR 水印定位(默认 0 关闭,见下)
  WM_OCR_MIN_SCORE         文字框最低置信度(默认 0.30,水印常被压得很淡)
  WM_OCR_MAX_SIDE          送入 OCR 前的最长边缩放上限(默认 1600,长图提速)
  WM_OCR_PAD               命中框外扩像素(默认 6,吃掉抗锯齿边缘)

**默认关闭的原因(2026-07-26)**:
整套去水印未达到"任意图片 100% 视觉去除"的验收标准就被搁置。
实测 137 张生产样本:漏抹 0,但 96/111 张存在画面损伤——
掩膜是 OCR 整框填充,框内被水印压住的正文/人像会一并消失。
且启用后每张图增加 7-45s(RapidOCR + 可能的 MI-GAN 推理),
而 OCR 主流程本就在跟 90s 超时搏斗,默认开启会拖垮重试队列。
需要时显式设 WM_OCR_LOCATE=1,并确认该场景能接受叠压处的内容损失。
详见 memory: watermark-removal-attempt-2026-07。
"""
import os
import re
import threading
import time as _time

WM_OCR_LOCATE = os.environ.get("WM_OCR_LOCATE", "0") not in ("0", "false", "False", "")
WM_OCR_MIN_SCORE = float(os.environ.get("WM_OCR_MIN_SCORE", "0.30"))
WM_OCR_MAX_SIDE = int(os.environ.get("WM_OCR_MAX_SIDE", "1600"))
WM_OCR_PAD = int(os.environ.get("WM_OCR_PAD", "6"))

_engine = None
_engine_err = None
_engine_lock = threading.Lock()
_call_lock = threading.Lock()


def _ensure_engine():
    """进程内单例加载 RapidOCR。失败只记一次,后续直接短路。"""
    global _engine, _engine_err
    if _engine is not None:
        return _engine
    if _engine_err is not None:
        return None
    with _engine_lock:
        if _engine is not None:
            return _engine
        if _engine_err is not None:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore
            _engine = RapidOCR()
            return _engine
        except Exception as exc:
            _engine_err = f"{type(exc).__name__}:{exc}"[:200]
            return None


def available():
    return bool(WM_OCR_LOCATE) and _ensure_engine() is not None


# Exposed for callers that iterate lines themselves
def keyword_hit_line(text: str, keywords) -> str:
    """返回第一个命中的关键词,无命中返回空串。公开版的严格匹配器。"""
    return _keyword_hit_strict(text, keywords)


def engine_error():
    return _engine_err


def _normalize(val: str) -> str:
    t = str(val or "").lower()
    t = t.replace("：", ":").replace("\uff29\uff24", "id").replace("\uff49\uff44", "id")
    t = re.sub(r"[\s\r\n\t`'\u201c\u201d\u2018\u2019\u00b7\u2022,\uff0c\u3002.!!\uff1f?\uff1a:\uff1b;/\\|_\-\u2014~\uff5e\[\]\u3010\u3011()\uff08\uff09<>\u300a\u300b{}]+", "", t)
    return t


def _keyword_hit_strict(text: str, keywords) -> str:
    """
    单行文字的严格关键词匹配,防止把正文短片段误判为水印。

    规则(按优先级):
    1. 关键词 ≥ 4 字符: 关键词标准化后 in 文本标准化中。
    2. 数字ID类 ("id:NNNNN"): 完整数字串必须出现在文本中。
    3. 纯数字关键词 ≥ 5 位: 数字串必须完整包含。
    4. prp 类: "prp" 必须出现,且数字部分有重叠。
    5. 短关键词 (<4 字符): 禁止,防止 "10"→"id:100079" 误触发。
    """
    norm = _normalize(text)
    if not norm:
        return ""
    # OCR 常见错字补偿
    adj = (norm
           .replace("1d", "id").replace("ld", "id")
           .replace("lD", "id").replace("1D", "id")
           .replace("0o", "0").replace("o0", "0"))
    for kw in (keywords or []):
        raw_kw = str(kw or "")
        if raw_kw.startswith("regex:"):
            try:
                if re.search(raw_kw[6:], text, re.IGNORECASE):
                    return raw_kw
            except re.error:
                pass
            continue
        nk = _normalize(raw_kw)
        if not nk:
            continue
        # --- id:NNNNN 类 (e.g. "id:100079") ---
        if nk.startswith("id") and any(c.isdigit() for c in nk):
            digits = "".join(c for c in nk if c.isdigit())
            text_work = adj or norm
            text_digits = "".join(c for c in text_work if c.isdigit())
            if len(digits) < 5 or digits not in text_digits:
                continue
            # 必须同时出现 "id" 字样,否则任何含该数字串的正文都会被误判。
            # 实测误报:"资料来源：汽车之家、各品牌官网：100079" 命中 id:100079。
            if "id" not in text_work:
                continue
            # 正文行通常很长且含大量非数字内容;水印行是 "ID:100079" 这种短串。
            # 用"数字+id 占比"过滤掉长正文。
            core_len = len(digits) + 2
            if len(text_work) > core_len * 3:
                continue
            return raw_kw
        # --- prp 类 (e.g. "prp7878") ---
        if nk.startswith("prp"):
            digits = "".join(c for c in nk if c.isdigit())
            text_work = adj or norm
            if "prp" not in text_work:
                continue
            if not digits:
                return raw_kw
            text_digits = "".join(c for c in text_work if c.isdigit())
            if digits in text_digits:
                return raw_kw
            # 允许末尾被截断:关键词数字的前4位在文本数字中
            if len(digits) >= 4 and digits[:4] in text_digits:
                return raw_kw
            continue
        # --- 纯数字关键词 ---
        if nk.isdigit():
            if len(nk) < 5:
                continue  # 太短,过于宽泛
            text_digits = "".join(c for c in norm if c.isdigit())
            if nk not in text_digits:
                continue
            # 纯数字水印(如 100079)是"孤立短串";正文里同样的数字可能是
            # 引用来源/统计值。实测误报:
            # "资料来源：汽车之家、各品牌官网：100079"。
            # 要求整行基本就是这个数字(允许少量前后缀),否则视为正文。
            if len(norm) > len(nk) * 2 + 4:
                continue
            return raw_kw
        # --- 普通关键词 ---
        # CJK 与纯 ASCII 分别定阈:3 个汉字的信息量已足够专指(如"小植物"),
        # 而 3 个拉丁字符太宽泛,要求 4 起。
        cjk_count = sum(1 for c in nk if "一" <= c <= "鿿")
        min_len = 3 if cjk_count >= 3 else 4
        if len(nk) < min_len:
            continue
        text_work = adj or norm
        if nk in text_work:
            return raw_kw
        # 反向包含:OCR 常把水印截断("加小植物"←"加小植物微信")或只识别出一半。
        # 只对 CJK 开放,且要求识别文本本身有 ≥3 个汉字,避免短数字/字母误匹配。
        if cjk_count >= 3:
            text_cjk = sum(1 for c in text_work if "一" <= c <= "鿿")
            if text_cjk >= 3 and text_work in nk:
                return raw_kw
    return ""


def _decode_and_scale(image_bytes):
    """解码 + 限制最长边。返回 (img, scale),scale 是"原图坐标 = OCR坐标 / scale"。"""
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    buf = np.frombuffer(image_bytes, dtype="uint8")
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        return None, 1.0
    h, w = img.shape[:2]
    long_side = max(w, h)
    if WM_OCR_MAX_SIDE > 0 and long_side > WM_OCR_MAX_SIDE:
        scale = float(WM_OCR_MAX_SIDE) / float(long_side)
        img = cv2.resize(
            img,
            (max(1, int(w * scale)), max(1, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
        return img, scale
    return img, 1.0


def detect_text_lines(image_bytes):
    """返回原图坐标系下的全部文字行 [{"box":(x0,y0,x1,y1),"text","score"}]。"""
    engine = _ensure_engine()
    if engine is None:
        return [], f"engine_unavailable:{_engine_err}"
    try:
        img, scale = _decode_and_scale(image_bytes)
        if img is None:
            return [], "decode_failed"
        # RapidOCR 内部非线程安全(onnxruntime session 复用),worker 多线程需串行。
        with _call_lock:
            result, _elapse = engine(img)
        lines = []
        for item in (result or []):
            try:
                quad, text, score = item[0], item[1], float(item[2])
            except Exception:
                continue
            if score < WM_OCR_MIN_SCORE:
                continue
            xs = [float(p[0]) / scale for p in quad]
            ys = [float(p[1]) / scale for p in quad]
            lines.append({
                "box": (int(min(xs)), int(min(ys)), int(max(xs)) + 1, int(max(ys)) + 1),
                "quad": [(int(float(p[0]) / scale), int(float(p[1]) / scale)) for p in quad],
                "text": str(text or ""),
                "score": round(score, 3),
            })
        return lines, "ok"
    except Exception as exc:
        return [], f"error:{type(exc).__name__}:{exc}"[:160]


def _fuzzy_keyword_hit(text: str, keywords) -> str:
    """
    容错关键词匹配,专用于"颜色候选框的 crop-OCR 确认"。

    为什么需要:半透明水印裁剪放大后 OCR 常出错字
    (实测 `加小植物微信：prp7878` → `加小模物微信4%rp7878`,"植"→"模","p"→"%")。
    严格匹配器会拒掉,导致真水印漏抹。这里允许少量字符不匹配。

    只在颜色已经确认同色的候选框上使用——颜色 + 模糊文字双重条件,
    仍然足以排除同色正文(行情数字裁剪后 OCR 读空,不会命中任何关键词)。
    """
    norm = _normalize(text)
    if not norm:
        return ""
    for kw in (keywords or []):
        raw_kw = str(kw or "")
        if raw_kw.startswith("regex:"):
            continue
        nk = _normalize(raw_kw)
        if len(nk) < 4:
            continue

        # --- 判据 1: CJK 字符集重叠 ---
        # OCR 错字是"字形相近的替换"(植→模、信→角),但不会把所有字都认错。
        # 用"关键词汉字有多少出现在识别文本里"衡量,与位置无关,对插入/删除鲁棒。
        kw_cjk = [c for c in nk if "一" <= c <= "鿿"]
        if len(kw_cjk) >= 3:
            present = sum(1 for c in kw_cjk if c in norm)
            if present / len(kw_cjk) >= 0.5:
                return raw_kw

        # --- 判据 2: prp+数字 的骨架 ---
        # `prp7878` 常被读成 `4%rp7878` / `%rp7` —— 字母被吃但数字尾巴还在。
        if nk.startswith("prp"):
            digits = "".join(c for c in nk if c.isdigit())
            tdigits = "".join(c for c in norm if c.isdigit())
            # "rp" 残留 + 数字前缀命中即可
            if "rp" in norm and digits and digits[:3] in tdigits:
                return raw_kw
    return ""


def confirm_boxes_by_crop_ocr(image_bytes, cand_boxes, keywords, upscale=3, fuzzy=True):
    """
    对候选框逐个裁剪放大后单独跑 OCR,只保留"确实读出水印关键词"的框。

    用途:颜色兜底路(wm_remove.find_same_color_watermark_boxes)会把同色正文
    (行情红涨幅数字等)一起抓进来。整图 OCR 读不出半透明水印,但把小框
    **裁出来放大**后往往能读出——用这个来给颜色候选做语义确认,
    避免误抹正文。

    返回 (confirmed_boxes, stats)。
    """
    t0 = _time.perf_counter()
    stats = {"image_key": image_key_of(cand_boxes), "checked": 0, "confirmed": 0,
             "elapsed_ms": 0, "reason": ""}
    engine = _ensure_engine()
    if engine is None or not cand_boxes:
        stats["reason"] = "engine_unavailable" if engine is None else "no_candidates"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], stats
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        buf = np.frombuffer(image_bytes, dtype="uint8")
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            stats["reason"] = "decode_failed"
            stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return [], stats
        h, w = img.shape[:2]
        out = []
        for entry in cand_boxes:
            box = entry.get("box") if isinstance(entry, dict) else entry
            if not box or len(box) != 4:
                continue
            # 裁剪时留白,给 OCR 上下文
            px = max(4, int((box[2] - box[0]) * 0.08))
            py = max(4, int((box[3] - box[1]) * 0.25))
            x0 = max(0, box[0] - px); y0 = max(0, box[1] - py)
            x1 = min(w, box[2] + px); y1 = min(h, box[3] + py)
            if x1 <= x0 or y1 <= y0:
                continue
            crop = img[y0:y1, x0:x1]
            if crop.size == 0:
                continue
            stats["checked"] += 1
            ch, cw = crop.shape[:2]
            sc = max(1, int(upscale))
            if max(ch, cw) * sc <= 2400:
                crop = cv2.resize(crop, (cw * sc, ch * sc), interpolation=cv2.INTER_CUBIC)
            try:
                with _call_lock:
                    res, _el = engine(crop)
            except Exception:
                continue
            text = " ".join(str(it[1]) for it in (res or []))
            hit = _keyword_hit_strict(text, keywords)
            if not hit and fuzzy:
                hit = _fuzzy_keyword_hit(text, keywords)
            if not hit:
                continue
            e2 = dict(entry)
            e2["text"] = text[:120]
            e2["keyword"] = hit
            e2["source"] = "color_match_ocr_confirmed"
            out.append(e2)
        stats["confirmed"] = len(out)
        stats["reason"] = "confirmed" if out else "none_confirmed"
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return out, stats
    except Exception as exc:
        stats["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        stats["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], stats


def image_key_of(_boxes):
    return None


def locate_watermark_boxes(image_bytes, keywords, image_key=None):
    """
    用本地 OCR 找出包含水印关键词的文字框。

    返回:
      boxes: list of {
        "box": (x0,y0,x1,y1),        # 原图坐标,已外扩 WM_OCR_PAD
        "quad": [(x,y)×4],            # 原始四点框(不含外扩)
        "text": str,                   # OCR 识别文本
        "keyword": str,                # 命中的关键词
        "score": float,                # OCR 置信度
        "crop_box": "x0,y0,x1,y1",   # 字符串格式,供 wm_remove 接口直接使用
      }
      stats: dict
    """
    t0 = _time.perf_counter()
    base = {
        "image_key": image_key,
        "applied": False,
        "elapsed_ms": 0,
        "reason": "",
        "line_count": 0,
        "hit_count": 0,
    }
    if not WM_OCR_LOCATE:
        base["reason"] = "disabled"
        base["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], base
    try:
        lines, detect_reason = detect_text_lines(image_bytes)
        base["line_count"] = len(lines)
        if detect_reason != "ok":
            base["reason"] = detect_reason
            base["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
            return [], base

        # 解原图尺寸(用于 pad clip)
        try:
            import cv2  # type: ignore
            import numpy as _np
            buf = _np.frombuffer(image_bytes, dtype="uint8")
            _img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
            img_h, img_w = _img.shape[:2] if _img is not None else (0, 0)
        except Exception:
            img_w, img_h = 0, 0

        pad = max(0, WM_OCR_PAD)
        boxes = []
        for line in lines:
            hit = _keyword_hit_strict(line["text"], keywords)
            if not hit:
                continue
            x0, y0, x1, y1 = line["box"]
            if img_w > 0 and img_h > 0:
                x0 = max(0, x0 - pad)
                y0 = max(0, y0 - pad)
                x1 = min(img_w, x1 + pad)
                y1 = min(img_h, y1 + pad)
            else:
                x0 = max(0, x0 - pad)
                y0 = max(0, y0 - pad)
                x1 = x1 + pad
                y1 = y1 + pad
            boxes.append({
                "box": (x0, y0, x1, y1),
                "quad": line["quad"],
                "text": line["text"],
                "keyword": hit,
                "score": line["score"],
                "crop_box": f"{x0},{y0},{x1},{y1}",
            })

        base.update({
            "applied": bool(boxes),
            "hit_count": len(boxes),
            "elapsed_ms": int((_time.perf_counter() - t0) * 1000),
            "reason": "ocr_located" if boxes else "no_keyword_hit",
        })
        return boxes, base

    except Exception as exc:
        base["reason"] = f"error:{type(exc).__name__}:{exc}"[:160]
        base["elapsed_ms"] = int((_time.perf_counter() - t0) * 1000)
        return [], base
