#!/usr/bin/env python3
"""Restart the OCR queue consumers so their memory returns to the operating system.

The consumers are Python processes whose allocator keeps the high-water mark of
every pass. After a few hours each of them holds several hundred megabytes,
which the kernel then pages out to swap on a 1.9 GB host - the OCR queue is the
fast consumer of image OCR, so the number of consumers stays as it is, but
their footprint has to be reclaimed.

The environment is taken from a running consumer so that the provider keys and
the endpoints stay exactly as the launcher configured them.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

TRADING_DIR = Path(os.environ.get("TRADING_DIR", "/app/msgflowtrading"))
CONSUMER = "ocr_queue_consumer.py"
LOG_FILE = Path(os.environ.get("OCR_CONSUMER_LOG", "/var/log/msgflow-ocr-consumer.log"))


def consumer_pids() -> list[int]:
    pids: list[int] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as handle:
                command = handle.read().decode("utf-8", "replace")
        except OSError:
            continue
        if CONSUMER in command:
            pids.append(int(entry))
    return pids


def environment_file(path: Path) -> dict[str, str]:
    """The variables of an env file: KEY=VALUE lines, quotes stripped."""
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip("\"\'")
    return env


def unit_environment(unit: str) -> dict[str, str]:
    """The Environment= lines of a systemd unit.

    The provider keys of the OCR consumers are not in the env file, they come
    from the unit of the dynamic worker, so a restart without a running
    consumer has to read them from there.
    """
    result = subprocess.run(
        ["systemctl", "show", unit, "--property=Environment", "--value"],
        capture_output=True,
        text=True,
    )
    env: dict[str, str] = {}
    for item in (result.stdout or "").split():
        if "=" in item:
            key, value = item.split("=", 1)
            env[key.strip()] = value.strip().strip("\"\'")
    return env


def environment_of(pid: int) -> dict[str, str] | None:
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            raw = handle.read().decode("utf-8", "replace")
    except OSError:
        return None
    env: dict[str, str] = {}
    for item in raw.split("\0"):
        if "=" in item:
            key, value = item.split("=", 1)
            env[key] = value
    return env


def remove_stale_leases() -> int:
    """Drop the leases of consumers that are no longer running.

    The shard lease is a heartbeat file with a TTL of seven minutes. A
    consumer that is killed leaves it behind, and the next instance refuses
    to start until it expires. A lease whose owner is gone is stale by
    definition, so it can go.
    """
    removed = 0
    state_dir = TRADING_DIR / "tmp_state"
    if not state_dir.is_dir():
        return 0
    for lease in state_dir.glob("ocr_queue_consumer_*.lease.json"):
        try:
            payload = json.loads(lease.read_text(encoding="utf-8", errors="replace"))
            owner_pid = int(payload.get("ownerPid", 0) or 0)
        except (OSError, ValueError, TypeError):
            owner_pid = 0
        if owner_pid > 0:
            try:
                os.kill(owner_pid, 0)
                continue  # the owner is alive, the lease is valid
            except OSError:
                pass
        try:
            lease.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def main() -> int:
    pids = consumer_pids()
    # A running consumer carries the exact environment it was started with.
    # Without one, the environment is rebuilt from the env file and the unit of
    # the dynamic worker, which is where the provider keys live.
    env = environment_of(pids[0]) if pids else {}
    if not env:
        env = environment_file(TRADING_DIR / ".env")
        env.update(unit_environment("msgflow-dynamic-worker"))
    count = int(env.get("OCR_QUEUE_CONSUMER_COUNT", "3") or "3")

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    # The consumers hold a file lock for their shard, so the new instances
    # have to wait for the old ones to be gone: starting them earlier makes
    # them exit with "another shard instance is active".
    deadline = time.time() + 60
    while time.time() < deadline:
        if not consumer_pids():
            break
        time.sleep(1)
    else:
        print("the old OCR consumers did not exit", flush=True)
        return 1

    stale = remove_stale_leases()
    if stale:
        print(f"removed {stale} stale shard leases", flush=True)

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log = open(LOG_FILE, "ab", buffering=0)
    for index in range(count):
        child_env = dict(env)
        child_env["OCR_QUEUE_CONSUMER_COUNT"] = str(count)
        child_env["OCR_QUEUE_CONSUMER_INDEX"] = str(index)
        subprocess.Popen(
            ["/usr/bin/python3", str(TRADING_DIR / CONSUMER)],
            env=child_env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    print(f"restarted {count} OCR consumers", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
