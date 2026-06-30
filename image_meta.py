import base64


def image_dims_from_bytes(raw):
    """无依赖地从图片字节头解析 (width, height)。支持 PNG/JPEG/GIF/BMP。"""
    n = len(raw)
    if n < 26:
        return 0, 0
    try:
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
        if raw[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(raw[6:8], "little"), int.from_bytes(raw[8:10], "little")
        if raw[:2] == b"BM":
            w = int.from_bytes(raw[18:22], "little", signed=True)
            h = int.from_bytes(raw[22:26], "little", signed=True)
            return abs(w), abs(h)
        if raw[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < n:
                if raw[i] != 0xFF:
                    i += 1
                    continue
                marker = raw[i + 1]
                if marker in (
                    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
                ):
                    h = int.from_bytes(raw[i + 5:i + 7], "big")
                    w = int.from_bytes(raw[i + 7:i + 9], "big")
                    return w, h
                if marker == 0x01 or 0xD0 <= marker <= 0xD9:
                    i += 2
                else:
                    i += 2 + int.from_bytes(raw[i + 2:i + 4], "big")
    except Exception:
        return 0, 0
    return 0, 0


def image_meta(b64_data):
    """返回 (size_bytes, width, height) — 解析失败 dims 给 0。"""
    try:
        raw = base64.b64decode(b64_data, validate=False)
    except Exception:
        return (len(b64_data), 0, 0)
    w, h = image_dims_from_bytes(raw)
    if not w or not h:
        try:
            from PIL import Image
            import io as _io
            with Image.open(_io.BytesIO(raw)) as im:
                w, h = im.size
        except Exception:
            pass
    return (len(raw), w, h)


def is_extreme_long_image(width, height, aspect=6.0, min_long=3000):
    """Return True for very tall/wide screenshots that should be OCR-split."""
    try:
        width = int(width or 0)
        height = int(height or 0)
        aspect = float(aspect)
        min_long = int(min_long)
    except Exception:
        return False
    if width <= 0 or height <= 0:
        return False
    long_side = max(width, height)
    short_side = min(width, height)
    return long_side >= min_long and (long_side / max(1, short_side)) >= aspect
