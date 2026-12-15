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


def main() -> int:
    pids = consumer_pids()
    if not pids:
        print("no OCR consumer is running", flush=True)
        return 0

    env = environment_of(pids[0]) or {}
    count = int(env.get("OCR_QUEUE_CONSUMER_COUNT", "3") or "3")

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    time.sleep(2)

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
