#!/usr/bin/env python3
"""Apply Web Admin channel tasks locally and publish sync_config.json."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

from channel_config_sync import config_file_lock, merge_admin_tasks, write_config_atomic


API_URL = "https://msgflow.vip/api/admin/channels/sync"
REPO_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = REPO_DIR / "sync_config.json"


def _ingest_token():
    """读取采集侧凭据：优先环境变量，其次本机 sync_config.json。"""
    token = str(os.environ.get("INGEST_SECRET", "")).strip()
    if token:
        return token
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return str(cfg.get("msgflowweb_ingest_token") or "").strip()
    except Exception:
        return ""


def run_git(args, cwd, check=True):
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if check and result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail[-1500:]}")
    return result


def read_json(path):
    with open(path, encoding="utf-8-sig") as stream:
        return json.load(stream)


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sync_channels_to_github():
    token = _ingest_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = requests.get(API_URL, headers=headers, timeout=(5, 20))
    response.raise_for_status()
    data = response.json()
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("Web Admin API response is missing a tasks list")

    with config_file_lock(CONFIG_FILE):
        live_config = read_json(CONFIG_FILE)
        merge_admin_tasks(live_config, tasks)
        write_config_atomic(CONFIG_FILE, live_config)
    print(f"[channel-sync] applied {len(tasks)} Web Admin tasks to the active config")

    for attempt in range(1, 4):
        run_git(["fetch", "origin", "master"], REPO_DIR)
        base = run_git(["rev-parse", "FETCH_HEAD"], REPO_DIR).stdout.strip()
        worktree = Path(tempfile.mkdtemp(prefix="msgflow-channel-sync-"))
        os.rmdir(worktree)
        added_worktree = False
        try:
            run_git(["worktree", "add", "--detach", str(worktree), base], REPO_DIR)
            added_worktree = True
            remote_config_path = worktree / "sync_config.json"
            original_config = read_json(remote_config_path) if remote_config_path.exists() else {}
            remote_config = dict(original_config)

            merge_admin_tasks(remote_config, tasks, runtime_fallback=live_config)
            published_config = remote_config

            if canonical_json(original_config) == canonical_json(published_config):
                print("[channel-sync] GitHub config is already current; no commit needed")
                return True

            write_config_atomic(remote_config_path, published_config)
            run_git(["add", "--", "sync_config.json"], worktree)
            run_git([
                "-c", "user.name=MsgFlow Channel Sync",
                "-c", "user.email=msgflow-channel-sync@users.noreply.github.com",
                "commit", "-m", f"chore: sync {len(tasks)} channels from Web Admin",
            ], worktree)
            pushed = run_git(["push", "origin", "HEAD:master"], worktree, check=False)
            if pushed.returncode == 0:
                print(f"[channel-sync] GitHub updated from {base[:12]}")
                return True
            detail = (pushed.stderr or pushed.stdout).strip()
            print(f"[channel-sync] push attempt {attempt}/3 failed: {detail[-1000:]}", file=sys.stderr)
        finally:
            if added_worktree:
                run_git(["worktree", "remove", "--force", str(worktree)], REPO_DIR, check=False)
            if worktree.exists():
                shutil.rmtree(worktree)

    return False


if __name__ == "__main__":
    try:
        success = sync_channels_to_github()
    except Exception as exc:
        print(f"[channel-sync] failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        success = False
    sys.exit(0 if success else 1)
