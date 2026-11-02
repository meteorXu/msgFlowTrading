#!/usr/bin/env python3
"""Dynamic interval worker that fetches messages based on configurable interval from admin settings."""

import os
import sys
import time
import subprocess
import requests
import json
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
MSGFLOW_SCRIPT = BASE_DIR / "msgflowtrading.py"
SYNC_CONFIG_FILE = BASE_DIR / "sync_config.json"
API_BASE = os.environ.get("MSGFLOW_API_BASE", "https://msgflow.vip")
SETTINGS_API = f"{API_BASE}/api/internal/settings/fetch-interval"
CHANNELS_SYNC_API = f"{API_BASE}/api/admin/channels/sync"
DEFAULT_INTERVAL = 300  # 5 minutes default
CONFIG_CHECK_INTERVAL = 85200  # Revalidate before 24h, allowing for a 10-minute fetch run
IS_WINDOWS = sys.platform == "win32"

def get_ingest_token():
    """Read the existing internal API credential without logging its value."""
    token = os.environ.get("INGEST_SECRET", "").strip()
    if token:
        return token

    try:
        with open(SYNC_CONFIG_FILE, "r", encoding="utf-8") as config_file:
            config = json.load(config_file)
        return str(config.get("msgflowweb_ingest_token") or "").strip()
    except (OSError, ValueError, TypeError):
        return ""

def get_fetch_interval(current_interval=None, etag=None):
    """Fetch the single scheduler setting, retaining the last good value on errors."""
    print(f"[Worker] Fetching settings from {SETTINGS_API}...", flush=True)
    token = get_ingest_token()
    if not token:
        print("[Worker] Settings API credential is not configured; retaining current interval", flush=True)
        return current_interval or DEFAULT_INTERVAL, etag

    headers = {"Authorization": f"Bearer {token}"}
    if etag:
        headers["If-None-Match"] = etag

    try:
        response = requests.get(SETTINGS_API, headers=headers, timeout=10)
        print(f"[Worker] Settings response: HTTP {response.status_code}", flush=True)
        if response.status_code == 304:
            return current_interval or DEFAULT_INTERVAL, response.headers.get("ETag", etag)

        if response.status_code == 200:
            settings = response.json()
            interval = settings.get("fetch_interval_seconds")
            parsed_interval = int(interval)
            if parsed_interval > 0:
                print(f"[Worker] Got interval: {parsed_interval}s", flush=True)
                return parsed_interval, response.headers.get("ETag", etag)
            print("[Worker] Invalid fetch interval; retaining current value", flush=True)
    except Exception as e:
        print(f"[Worker] Failed to fetch settings: {e}", flush=True)
    return current_interval or DEFAULT_INTERVAL, etag

def sync_channels():
    """Sync channel configuration from Web admin API."""
    print(f"[Worker] Syncing channels from {CHANNELS_SYNC_API}...", flush=True)
    try:
        token = get_ingest_token()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = requests.get(CHANNELS_SYNC_API, headers=headers, timeout=10)
        print(f"[Worker] Channels response: HTTP {response.status_code}", flush=True)
        if response.status_code != 200:
            print(f"[Worker] Channel sync failed: HTTP {response.status_code}")
            return False

        data = response.json()
        tasks = data.get("tasks", [])

        # Load existing config
        with open(SYNC_CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = json.load(f)

        # Convert API format to sync_config.json format
        channels = []
        for task in tasks:
            channels.append({
                "id": task["channelUuid"],
                "name": task["group_name"],
                "chat_id": task["chat_ids"][0] if task["chat_ids"] else "",
                "init_time": task.get("init_time", "2026-10-12 00:00:00"),
                "ocr_enabled": task.get("ocr_enabled", True)
            })

        # Check if channels changed
        old_ids = {c["id"] for c in config.get("channels", [])}
        new_ids = {c["id"] for c in channels}

        if old_ids != new_ids:
            added = new_ids - old_ids
            removed = old_ids - new_ids
            if added:
                print(f"[Worker] Added channels: {added}")
            if removed:
                print(f"[Worker] Removed channels: {removed}")

            config["channels"] = channels

            with open(SYNC_CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(config, f, ensure_ascii=False, indent=2)

            print(f"[Worker] Synced {len(channels)} channels from API")
            return True

        return False
    except Exception as e:
        print(f"[Worker] Channel sync error: {e}")
        return False

def run_msgflow():
    """Run the msgflowtrading.py script."""
    try:
        creation_flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
        result = subprocess.run(
            [sys.executable, str(MSGFLOW_SCRIPT)],
            capture_output=True,
            timeout=600,
            creationflags=creation_flags,
        )
        print(f"[Worker] Fetch completed with exit code {result.returncode}")
        if result.stdout:
            print(result.stdout.decode('utf-8', errors='replace'))
        if result.stderr:
            print(result.stderr.decode('utf-8', errors='replace'))
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print("[Worker] Fetch timeout after 600s")
        return False
    except Exception as e:
        print(f"[Worker] Fetch failed: {e}")
        return False

def main():
    print(f"[Worker] ========================================", flush=True)
    print(f"[Worker] Starting dynamic interval worker", flush=True)
    print(f"[Worker] Python: {sys.version}", flush=True)
    print(f"[Worker] Working dir: {os.getcwd()}", flush=True)
    print(f"[Worker] Settings API: {SETTINGS_API}", flush=True)
    print(f"[Worker] NOTE: Channels sync now handled by webhook /sync-channels", flush=True)
    print(f"[Worker] ========================================", flush=True)
    sys.stdout.flush()

    print(f"[Worker] Step 1: Getting fetch interval...", flush=True)
    current_interval, settings_etag = get_fetch_interval()
    print(f"[Worker] Initial fetch interval: {current_interval}s", flush=True)
    print(f"[Worker] Step 2: Entering main loop...", flush=True)
    sys.stdout.flush()

    last_config_check = time.time()
    last_run = 0

    while True:
        now = time.time()

        # Check for config updates periodically
        if now - last_config_check >= CONFIG_CHECK_INTERVAL:
            new_interval, settings_etag = get_fetch_interval(current_interval, settings_etag)
            if new_interval != current_interval:
                print(f"[Worker] Interval changed: {current_interval}s -> {new_interval}s")
                current_interval = new_interval

            last_config_check = now

        # Run fetch if interval has elapsed
        if now - last_run >= current_interval:
            print(f"[Worker] Running fetch (interval: {current_interval}s)")
            run_msgflow()
            last_run = now

        # Sleep for 1 second to avoid busy waiting
        time.sleep(1)

if __name__ == "__main__":
    main()
