#!/usr/bin/env python3
"""Image download, compression, and ingest payload helpers for OCR."""

import base64
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import time

IS_WINDOWS = sys.platform == "win32"

from pathlib import Path

from image_meta import image_dims_from_bytes, is_extreme_long_image
from lark_client import build_env
from ocr_logging import ocr_event

try:
    from image_compress_crossplatform import compress_image as pillow_compress_image
    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False


COMPRESS_THRESHOLD_KB = 500
JPEG_QUALITY_TEXT = 80
JPEG_QUALITY_OTHER = 65
DOWNLOAD_WORKERS = 6
TERMINAL_DOWNLOAD_FAILURES = frozenset({
    "resource_deleted",
    "resource_permission_failed",
})
LONG_IMAGE_SPLIT_ASPECT = float(os.environ.get("OCR_LONG_SPLIT_ASPECT", "6"))
LONG_IMAGE_SPLIT_MIN_LONG = int(os.environ.get("OCR_LONG_SPLIT_MIN_LONG", "3000"))
LONG_IMAGE_PRESERVE_ASPECT = float(os.environ.get("OCR_LONG_PRESERVE_ASPECT", "4"))
LONG_IMAGE_PRESERVE_MIN_LONG = int(os.environ.get("OCR_LONG_PRESERVE_MIN_LONG", "1800"))
LEGACY_IMAGE_PLACEHOLDER = "[图片]"


def normalize_ocr_text(ocr_text):
    text = str(ocr_text or "").strip()
    if text == LEGACY_IMAGE_PLACEHOLDER:
        return ""
    return text


def has_ocr_text(ocr_text):
    return bool(normalize_ocr_text(ocr_text))


def image_ingest_entry(image_key: str, ocr_text):
    normalized = normalize_ocr_text(ocr_text)
    if normalized:
        return {"imageKey": image_key, "ocrText": normalized, "ocrStatus": "success"}
    return {"imageKey": image_key, "ocrText": "", "ocrStatus": "failed"}


def _classify_image(img_path):
    size = img_path.stat().st_size
    if size < 200 * 1024:
        return "text"
    if size > 2 * 1024 * 1024:
        return "photo"
    return "chart"


def _compress_image(img_path, image_key):
    if not IS_WINDOWS and HAS_PILLOW:
        pillow_compress_image(img_path, image_key)
        return img_path

    if not IS_WINDOWS:
        print(f"[OCR] Skipping compression on Linux (Pillow not available): {image_key}")
        return img_path

    input_path = Path(img_path).resolve()
    output_path = Path(img_path).with_suffix(".compress.jpg").resolve()

    img_type = _classify_image(input_path)
    if img_type == "text":
        max_dim, quality = 2048, JPEG_QUALITY_TEXT
    elif img_type == "chart":
        max_dim, quality = 2048, JPEG_QUALITY_OTHER
    else:
        max_dim, quality = 1920, JPEG_QUALITY_OTHER

    script = (
        f"Add-Type -AssemblyName System.Drawing; "
        f"$img = [System.Drawing.Image]::FromFile('{input_path}'); "
        f"$w = $img.Width; $h = $img.Height; "
        f"$ratio = 1.0; "
        f"if ($w -gt {max_dim} -or $h -gt {max_dim}) {{ "
        f"  if ($w -gt $h) {{ $ratio = [double]{max_dim} / $w }} "
        f"  else {{ $ratio = [double]{max_dim} / $h }} "
        f"}}; "
        f"$newW = [int]($w * $ratio); $newH = [int]($h * $ratio); "
        f"$bmp = New-Object System.Drawing.Bitmap($newW, $newH); "
        f"$g = [System.Drawing.Graphics]::FromImage($bmp); "
        f"$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
        f"$g.DrawImage($img, 0, 0, $newW, $newH); "
        f"$jpegCodec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object {{ $_.MimeType -eq 'image/jpeg' }}; "
        f"$ep = New-Object System.Drawing.Imaging.EncoderParameters(1); "
        f"$ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, {quality}); "
        f"$bmp.Save('{output_path}', $jpegCodec, $ep); "
        f"$g.Dispose(); $bmp.Dispose(); $img.Dispose(); "
        f"Start-Sleep -Milliseconds 200; "
        f"if (Test-Path '{output_path}') {{ Write-Output 'OK' }}"
    )
    try:
        result = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0,
        )
        if result.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            try:
                sz_before = input_path.stat().st_size
                shutil.move(str(output_path), str(input_path))
                sz_after = input_path.stat().st_size
                print(f"[OCR] Compressed {image_key}: {sz_before/1024:.0f}KB -> {sz_after/1024:.0f}KB type={img_type}")
            except OSError as e:
                if e.errno == 22:
                    time.sleep(0.5)
                    try:
                        sz_before = input_path.stat().st_size
                        shutil.move(str(output_path), str(input_path))
                        sz_after = input_path.stat().st_size
                        print(f"[OCR] Compressed (retry) {image_key}: {sz_before/1024:.0f}KB -> {sz_after/1024:.0f}KB type={img_type}")
                    except Exception as e2:
                        print(f"[OCR] Compression move retry failed for {image_key}: {e2}, using original")
                else:
                    print(f"[OCR] Compression move failed for {image_key}: {e}, using original")
    except Exception as e:
        print(f"[OCR] Compression failed for {image_key}: {e}")
    finally:
        if output_path.exists():
            try:
                output_path.unlink()
            except Exception:
                pass
    return img_path


def _should_preserve_for_long_split(img_path):
    try:
        raw = Path(img_path).read_bytes()
        w, h = image_dims_from_bytes(raw)
        if is_extreme_long_image(w, h, aspect=LONG_IMAGE_SPLIT_ASPECT, min_long=LONG_IMAGE_SPLIT_MIN_LONG):
            return True, w, h
        if is_extreme_long_image(w, h, aspect=LONG_IMAGE_PRESERVE_ASPECT, min_long=LONG_IMAGE_PRESERVE_MIN_LONG):
            return True, w, h
        return False, w, h
    except Exception:
        return False, 0, 0


def _download_image_single(base_dir, args):
    image_key, message_id, _ctx = args
    import platform
    print(f"[OCR][download][START] image_key={image_key} msg_id={message_id} platform={platform.system()} python={sys.version.split()[0]}")

    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "", image_key)
    if not safe_key or safe_key != image_key:
        print(f"[OCR][download][REJECTED] Invalid image_key: {image_key[:40]}")
        return (image_key, None, "invalid_image_key")

    # CRITICAL FIX: lark-cli 1.0.98+ blocks downloads to /root directory
    # Must use /tmp which is in the allowed list
    if IS_WINDOWS:
        img_path = base_dir / f"tmp_ocr_{safe_key}.png"
        img_filename = img_path.name  # Relative filename for Windows
        print(f"[OCR][download][PATH] Windows mode: {img_path}")
    else:
        # Linux: use /tmp directory to avoid lark-cli's /root denylist
        img_path = Path("/tmp") / f"tmp_ocr_{safe_key}.png"
        img_filename = img_path.name  # lark-cli requires a basename when cwd is /tmp
        print(f"[OCR][download][PATH] Linux mode: {img_path}")

    if img_path.exists():
        try:
            img_path.unlink()
            print(f"[OCR][download][CLEANUP] Removed existing file: {img_path}")
        except Exception as e:
            print(f"[OCR][download][CLEANUP_ERROR] Failed to remove: {e}")

    if IS_WINDOWS:
        cmd = (
            f"& lark-cli im +messages-resources-download "
            f"--message-id '{message_id}' --file-key '{image_key}' "
            f"--type image --output '{img_filename}' 2>&1"
        )
        print(f"[OCR][download][CMD] Windows PowerShell command executing...")
        proc = subprocess.Popen(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command", cmd],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=build_env(),
            cwd="/tmp" if not IS_WINDOWS else str(base_dir),
            creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0,
        )
    else:
        print(f"[OCR][download][CMD] Linux lark-cli command: msg_id={message_id} img_key={image_key} output={img_filename}")
        proc = subprocess.Popen(
            [
                "lark-cli", "im", "+messages-resources-download",
                "--message-id", message_id,
                "--file-key", image_key,
                "--type", "image",
                "--output", img_filename
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=build_env(),
            cwd="/tmp" if not IS_WINDOWS else str(base_dir),
        )
    try:
        print(f"[OCR][download][WAITING] Waiting for lark-cli to complete (timeout=30s)...")
        stdout, stderr = proc.communicate(timeout=30)
        print(f"[OCR][download][COMPLETED] lark-cli returned, checking file...")
    except subprocess.TimeoutExpired:
        proc.kill()
        print(f"[OCR][download][TIMEOUT] TIMEOUT >30s msg_id={message_id} image_key={image_key}")
        return (image_key, None, "timeout>30s")

    if not img_path.exists() or img_path.stat().st_size == 0:
        out = stdout.decode("utf-8", errors="replace").strip()
        err = stderr.decode("utf-8", errors="replace").strip()
        try:
            err_json = json.loads(out)
            reason = err_json.get("error", {}).get("message", out[:200])
        except Exception:
            reason = (out or err)[:200]
        combined_error = out + " " + err
        error_lower = combined_error.lower()
        if "14005" in combined_error or "resource has been deleted" in error_lower:
            reason = "resource_deleted"
        elif any(token in error_lower for token in (
            "401", "403", "unauthorized", "forbidden", "permission",
            "access denied", "not authorized", "99991663", "99991664",
        )):
            reason = "resource_permission_failed"
        print(f"[OCR][download][FAILED] File not created or empty: {img_path}")
        print(f"[OCR][download][FAILED] image_key={image_key} reason={reason}")
        return (image_key, None, reason)

    img_size = img_path.stat().st_size
    print(f"[OCR][download][SUCCESS] Downloaded: {img_path} size={img_size/1024:.1f}KB")

    if img_size > COMPRESS_THRESHOLD_KB * 1024:
        preserve_long, w, h = _should_preserve_for_long_split(img_path)
        if preserve_long:
            print(
                f"[OCR][compress][PRESERVE] Long image preserved for segmented OCR "
                f"{image_key} size={img_size/1024:.1f}KB dim={w}x{h}"
            )
        else:
            img_type = _classify_image(img_path)
            print(f"[OCR][compress][START] {image_key} size={img_size/1024:.1f}KB type={img_type}, compressing...")
            _compress_image(img_path, image_key)
            new_size = img_path.stat().st_size if img_path.exists() else 0
            print(f"[OCR][compress][DONE] {image_key} {img_size/1024:.1f}KB -> {new_size/1024:.1f}KB")

    try:
        print(f"[OCR][encode][START] Reading and encoding: {image_key}")
        b64 = base64.b64encode(img_path.read_bytes()).decode("utf-8")
        print(f"[OCR][encode][SUCCESS] Base64 length: {len(b64)} chars for {image_key}")
        img_path.unlink()
        print(f"[OCR][download][END] Complete cleanup: {image_key}")
        return (image_key, b64, None)
    except Exception as e:
        print(f"[OCR][encode][ERROR] Read/delete failed for {image_key}: {type(e).__name__}: {e}")
        return (image_key, None, f"read_failed:{type(e).__name__}:{e}")


def download_images_batch(base_dir, items, contexts=None, errors_out=None):
    if not items:
        return {}
    results = {}
    contexts = contexts or {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as executor:
        futures = {
            executor.submit(_download_image_single, base_dir, (ik, mid, contexts.get(ik) or {})): ik
            for ik, mid in items
        }
        for future in concurrent.futures.as_completed(futures):
            try:
                image_key, b64, reason = future.result()
                if b64:
                    results[image_key] = b64
                else:
                    if errors_out is not None:
                        errors_out[image_key] = str(reason or "download_failed")
                    ctx = contexts.get(image_key) or {}
                    if ctx:
                        ocr_event({
                            "channel_name": ctx.get("channel_name"),
                            "channel_uuid": ctx.get("channel_uuid"),
                            "chat_id": ctx.get("chat_id"),
                            "message_id": ctx.get("message_id"),
                            "image_key": image_key,
                            "attempts": ctx.get("attempts"),
                            "stage": "download",
                            "provider": "lark",
                            "status": "error",
                            "error_code": str(reason or "download_failed")[:200],
                        })
            except Exception as e:
                ik = futures[future]
                print(f"[OCR][download] thread exception {ik}: {e}")
    return results


def build_ocr_failure_results(image_keys, download_errors, retry_later_marker):
    """Keep batch OCR failures retryable while preserving terminal download errors."""
    results = {key: retry_later_marker for key in image_keys if key}
    results.update({
        key: reason
        for key, reason in (download_errors or {}).items()
        if reason in TERMINAL_DOWNLOAD_FAILURES
    })
    return results
