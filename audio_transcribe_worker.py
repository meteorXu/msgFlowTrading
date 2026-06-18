#!/usr/bin/env python3
"""
audio_transcribe_worker.py

Background worker for MsgFlow audio links:
1. Pull pending MP3/M4A/WAV/WEBM links from msgFlowWeb.
2. Download audio locally.
3. Normalize to low-bitrate speech audio with ffmpeg.
4. Split into <25MB chunks when needed.
5. Transcribe each chunk with OpenAI audio transcription.
6. POST the merged transcript and chunk records back to msgFlowWeb.

This intentionally runs as an external worker because downloads, ffmpeg and ASR can take minutes.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"
ENV_FILE = BASE_DIR / ".env.local"
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

MAX_UPLOAD_BYTES = 24 * 1024 * 1024
SEGMENT_SECONDS = 15 * 60
REQUEST_TIMEOUT = 60
DOWNLOAD_TIMEOUT = 180


def log(message: str, level: str = "INFO") -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{now}][{level}] {message}"
    print(line, flush=True)
    log_file = LOG_DIR / f"audio_transcribe_{datetime.now().strftime('%Y-%m-%d')}.log"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value and not os.environ.get(key):
            os.environ[key] = value


def load_config() -> dict[str, Any]:
    with open(CONFIG_FILE, encoding="utf-8-sig") as f:
        return json.load(f)


def web_base_url(cfg: dict[str, Any]) -> str:
    configured = cfg.get("msgflowweb_base_url")
    if configured:
        return str(configured).rstrip("/")
    ingest_url = str(cfg.get("msgflowweb_ingest_url") or "https://www.msgflow.vip/api/ingest")
    if "/api/" in ingest_url:
        return ingest_url.split("/api/", 1)[0].rstrip("/")
    parsed = urlparse(ingest_url)
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def auth_headers(cfg: dict[str, Any]) -> dict[str, str]:
    token = str(cfg.get("msgflowweb_ingest_token") or os.environ.get("INGEST_SECRET") or "").strip()
    if not token:
        raise RuntimeError("msgflowweb_ingest_token/INGEST_SECRET is not configured")
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def fetch_pending(cfg: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    url = f"{web_base_url(cfg)}/api/internal/audio-artifacts/pending?limit={limit}"
    resp = requests.get(url, headers=auth_headers(cfg), timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    items = data.get("items") or []
    if not isinstance(items, list):
        return []
    return items


def post_transcript(cfg: dict[str, Any], payload: dict[str, Any]) -> None:
    url = f"{web_base_url(cfg)}/api/internal/audio-artifacts/transcript"
    resp = requests.post(url, headers=auth_headers(cfg), json=payload, timeout=REQUEST_TIMEOUT)
    if resp.status_code >= 400:
        raise RuntimeError(f"transcript POST failed status={resp.status_code} body={resp.text[:300]}")


def trigger_summary(cfg: dict[str, Any], limit: int) -> dict[str, Any]:
    url = f"{web_base_url(cfg)}/api/internal/audio-artifacts/summarize?limit={limit}"
    resp = requests.post(url, headers=auth_headers(cfg), timeout=300)
    if resp.status_code >= 400:
        raise RuntimeError(f"summary trigger failed status={resp.status_code} body={resp.text[:300]}")
    return resp.json()


def safe_suffix(url: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in {".mp3", ".m4a", ".wav", ".webm", ".aac", ".flac", ".ogg"}:
        return suffix
    return ".mp3"


def download_audio(url: str, dest: Path) -> int:
    log(f"download start url={url}")
    with requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT) as resp:
        resp.raise_for_status()
        total = 0
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                total += len(chunk)
    log(f"download completed bytes={total} file={dest.name}")
    return total


def run_cmd(args: list[str], timeout: int = 600) -> None:
    log("exec " + " ".join(args[:2]) + " ...")
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed {args[0]} code={proc.returncode} stderr={proc.stderr[-500:]}")


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_duration(path: Path) -> float | None:
    probe = shutil.which("ffprobe")
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode == 0:
            return float(proc.stdout.strip())
    except Exception:
        return None
    return None


def normalize_audio(src: Path, dest: Path) -> Path:
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        if src.stat().st_size <= MAX_UPLOAD_BYTES:
            log("ffmpeg missing; using original file because it is under upload limit", "WARN")
            return src
        raise RuntimeError("ffmpeg not found and source audio is larger than upload limit")
    run_cmd([
        ffmpeg,
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-b:a",
        "32k",
        str(dest),
    ])
    log(f"normalized bytes={dest.stat().st_size} file={dest.name}")
    return dest


def split_audio(src: Path, work_dir: Path) -> list[Path]:
    if src.stat().st_size <= MAX_UPLOAD_BYTES:
        return [src]
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found; cannot split audio over upload limit")
    pattern = work_dir / "chunk_%03d.mp3"
    run_cmd([
        ffmpeg,
        "-y",
        "-i",
        str(src),
        "-f",
        "segment",
        "-segment_time",
        str(SEGMENT_SECONDS),
        "-reset_timestamps",
        "1",
        str(pattern),
    ])
    chunks = sorted(work_dir.glob("chunk_*.mp3"))
    if not chunks:
        raise RuntimeError("ffmpeg did not produce audio chunks")
    oversized = [p.name for p in chunks if p.stat().st_size > MAX_UPLOAD_BYTES]
    if oversized:
        raise RuntimeError(f"audio chunks still exceed upload limit: {oversized[:3]}")
    log(f"split completed chunks={len(chunks)}")
    return chunks


def transcribe_file(path: Path, model: str, endpoint: str, api_key: str) -> str:
    headers = {"Authorization": f"Bearer {api_key}"}
    with open(path, "rb") as f:
        files = {"file": (path.name, f, "audio/mpeg")}
        data = {"model": model}
        resp = requests.post(endpoint, headers=headers, data=data, files=files, timeout=600)
    if resp.status_code >= 400:
        raise RuntimeError(f"ASR failed status={resp.status_code} body={resp.text[:500]}")
    payload = resp.json()
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError(f"ASR returned empty text for {path.name}")
    return text.strip()


def process_item(cfg: dict[str, Any], item: dict[str, Any]) -> bool:
    api_key = os.environ.get("AUDIO_TRANSCRIBE_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("AUDIO_TRANSCRIBE_API_KEY/OPENAI_API_KEY is not configured")
    model = os.environ.get("AUDIO_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
    endpoint = os.environ.get("AUDIO_TRANSCRIBE_ENDPOINT", "https://api.openai.com/v1/audio/transcriptions")

    link_id = item["linkId"]
    message_id = item["messageId"]
    url = item["url"]
    log(f"item start linkId={link_id} channel={item.get('channelName')} url={url}")

    with tempfile.TemporaryDirectory(prefix="msgflow_audio_") as tmp:
      work_dir = Path(tmp)
      source = work_dir / f"source{safe_suffix(url)}"
      source_bytes = download_audio(url, source)
      normalized = normalize_audio(source, work_dir / "normalized.mp3")
      normalized_bytes = normalized.stat().st_size
      duration_sec = ffprobe_duration(normalized)
      chunks = split_audio(normalized, work_dir)

      transcript_chunks = []
      for idx, chunk in enumerate(chunks):
          start_sec = idx * SEGMENT_SECONDS
          end_sec = start_sec + SEGMENT_SECONDS
          if duration_sec is not None:
              end_sec = min(end_sec, duration_sec)
          log(f"transcribe chunk={idx + 1}/{len(chunks)} bytes={chunk.stat().st_size}")
          text = transcribe_file(chunk, model, endpoint, api_key)
          transcript_chunks.append({
              "sequence": idx,
              "startSec": start_sec,
              "endSec": end_sec,
              "text": text,
              "status": "success",
          })

      transcript = "\n\n".join(
          f"[chunk {chunk['sequence'] + 1} {int(chunk['startSec'])}-{int(chunk['endSec'])}s]\n{chunk['text']}"
          for chunk in transcript_chunks
      )
      post_transcript(cfg, {
          "linkId": link_id,
          "messageId": message_id,
          "transcript": transcript,
          "chunks": transcript_chunks,
          "model": model,
          "provider": "openai",
          "durationSec": duration_sec,
          "sourceBytes": source_bytes,
          "normalizedBytes": normalized_bytes,
      })
      log(f"item completed linkId={link_id} chunks={len(chunks)} transcriptChars={len(transcript)}")
      return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()

    load_dotenv(ENV_FILE)
    cfg = load_config()
    items = fetch_pending(cfg, args.limit)
    log(f"pending fetched count={len(items)} limit={args.limit}")
    ok = 0
    failed = 0
    for item in items:
        try:
            if process_item(cfg, item):
                ok += 1
        except Exception as exc:
            failed += 1
            log(f"item failed linkId={item.get('linkId')} error={type(exc).__name__}: {exc}", "ERROR")
    if ok > 0:
        try:
            summary = trigger_summary(cfg, max(ok, 1))
            log(f"summary triggered result={summary}")
        except Exception as exc:
            failed += 1
            log(f"summary trigger failed error={type(exc).__name__}: {exc}", "ERROR")
    log(f"batch finished ok={ok} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
