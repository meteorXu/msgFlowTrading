#!/usr/bin/env python3
"""Cross-platform image compression using Pillow."""

import sys
from pathlib import Path
from PIL import Image

JPEG_QUALITY_TEXT = 80
JPEG_QUALITY_OTHER = 65


def classify_image(img_path):
    size = img_path.stat().st_size
    if size < 200 * 1024:
        return "text"
    if size > 2 * 1024 * 1024:
        return "photo"
    return "chart"


def compress_image(img_path, image_key):
    """Compress image using Pillow (cross-platform)."""
    input_path = Path(img_path).resolve()
    output_path = input_path.with_suffix(".compress.jpg")

    img_type = classify_image(input_path)
    if img_type == "text":
        max_dim, quality = 2048, JPEG_QUALITY_TEXT
    elif img_type == "chart":
        max_dim, quality = 2048, JPEG_QUALITY_OTHER
    else:
        max_dim, quality = 1920, JPEG_QUALITY_OTHER

    try:
        with Image.open(input_path) as img:
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGB")

            w, h = img.size
            ratio = 1.0
            if w > max_dim or h > max_dim:
                ratio = max_dim / max(w, h)

            if ratio < 1.0:
                new_w = int(w * ratio)
                new_h = int(h * ratio)
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

            img.save(output_path, "JPEG", quality=quality, optimize=True)

        if output_path.exists() and output_path.stat().st_size > 0:
            sz_before = input_path.stat().st_size
            output_path.replace(input_path)
            sz_after = input_path.stat().st_size
            print(f"[OCR] Compressed {image_key}: {sz_before/1024:.0f}KB -> {sz_after/1024:.0f}KB type={img_type}")
        return True
    except Exception as e:
        print(f"[OCR] Compression failed for {image_key}: {e}")
        if output_path.exists():
            output_path.unlink()
        return False
