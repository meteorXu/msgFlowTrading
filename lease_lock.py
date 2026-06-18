#!/usr/bin/env python3
"""Per-channel file lease helpers."""

import datetime
import json
import os
import socket
import threading
import time
import uuid
from contextlib import contextmanager


@contextmanager
def chat_file_lock(state_dir, chat_id):
    lease_path = state_dir / f"{chat_id}.lease.json"
    lease_ttl = int(os.environ.get("MSGFLOW_LEASE_TTL_SEC", "420"))
    heartbeat_sec = max(5, min(60, lease_ttl // 4))
    owner = f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex}"
    stop_event = threading.Event()

    def lease_payload():
        now = time.time()
        return {
            "owner": owner,
            "ownerPid": os.getpid(),
            "startedAt": datetime.datetime.fromtimestamp(now).isoformat(),
            "heartbeatAt": datetime.datetime.fromtimestamp(now).isoformat(),
            "expiresAt": datetime.datetime.fromtimestamp(now + lease_ttl).isoformat(),
            "expiresAtTs": now + lease_ttl,
        }

    def write_lease():
        tmp = lease_path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(lease_payload(), ensure_ascii=False), encoding="utf-8")
        tmp.replace(lease_path)

    def current_owner():
        try:
            data = json.loads(lease_path.read_text(encoding="utf-8-sig"))
            return data.get("owner"), float(data.get("expiresAtTs") or 0)
        except Exception:
            return None, 0

    def heartbeat():
        while not stop_event.wait(heartbeat_sec):
            try:
                existing_owner, _ = current_owner()
                if existing_owner != owner:
                    return
                write_lease()
            except Exception as exc:
                print(f"[LEASE] heartbeat failed chat={chat_id}: {exc}")

    acquired = False
    heartbeat_thread = None
    try:
        existing_owner, expires_at = current_owner()
        now = time.time()
        if existing_owner and expires_at > now:
            yield False
            return
        write_lease()
        acquired = True
        heartbeat_thread = threading.Thread(target=heartbeat, name=f"lease-{chat_id[:8]}", daemon=True)
        heartbeat_thread.start()
        yield True
    except Exception as exc:
        print(f"[LEASE] acquire failed chat={chat_id}: {exc}")
        yield False
    finally:
        if acquired:
            stop_event.set()
            if heartbeat_thread:
                heartbeat_thread.join(timeout=2)
            try:
                existing_owner, _ = current_owner()
                if existing_owner == owner and lease_path.exists():
                    lease_path.unlink()
            except Exception:
                pass
