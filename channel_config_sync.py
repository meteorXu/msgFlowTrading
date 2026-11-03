"""Merge Web Admin channel tasks into Trading runtime configuration."""

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def merge_admin_tasks(config, incoming_tasks, runtime_fallback=None):
    if not isinstance(incoming_tasks, list):
        raise ValueError("Web channel sync response must contain a tasks list")

    existing_tasks = config.get("tasks", [])
    if not isinstance(existing_tasks, list):
        existing_tasks = []
    existing_by_id = {
        task.get("channelUuid"): task
        for task in existing_tasks
        if isinstance(task, dict) and task.get("channelUuid")
    }
    fallback_tasks = (runtime_fallback or {}).get("tasks", [])
    if not isinstance(fallback_tasks, list):
        fallback_tasks = []
    fallback_by_id = {
        task.get("channelUuid"): task
        for task in fallback_tasks
        if isinstance(task, dict) and task.get("channelUuid")
    }
    seen = set()
    merged = []

    for source in incoming_tasks:
        if not isinstance(source, dict):
            raise ValueError("Web channel sync task must be an object")
        channel_id = str(source.get("channelUuid") or "").strip()
        group_name = str(source.get("group_name") or "").strip()
        chat_ids = source.get("chat_ids")
        if not channel_id or not group_name or not isinstance(chat_ids, list):
            raise ValueError("Web channel sync task is missing channelUuid, group_name, or chat_ids")
        if channel_id in seen:
            raise ValueError(f"Duplicate channelUuid in Web channel sync response: {channel_id}")
        seen.add(channel_id)

        task = dict(source)
        previous = existing_by_id.get(channel_id)
        fallback = fallback_by_id.get(channel_id)
        task.setdefault("fail_count", 0)
        if previous:
            try:
                fail_count = max(0, int(previous.get("fail_count", 0)))
            except (TypeError, ValueError):
                fail_count = 0
            task["fail_count"] = fail_count
            if fail_count >= 10 and previous.get("enable") is False:
                task["enable"] = False
        if "keywords" not in task and fallback and "keywords" in fallback:
            task["keywords"] = fallback["keywords"]
        elif "keywords" not in task and previous and "keywords" in previous:
            task["keywords"] = previous["keywords"]
        merged.append(task)

    config["tasks"] = merged
    return config


def merge_runtime_task_state(latest_config, batch_config):
    latest_tasks = latest_config.get("tasks", [])
    if not isinstance(latest_tasks, list):
        latest_tasks = []
    batch_tasks = batch_config.get("tasks", [])
    if not isinstance(batch_tasks, list):
        batch_tasks = []
    batch_by_id = {
        task.get("channelUuid"): task
        for task in batch_tasks
        if isinstance(task, dict) and task.get("channelUuid")
    }
    for task in latest_tasks:
        previous = batch_by_id.get(task.get("channelUuid"))
        if not previous:
            continue
        for key in ("enable", "fail_count"):
            if key in previous:
                task[key] = previous[key]
    return latest_config


@contextmanager
def config_file_lock(path):
    lock_path = Path(f"{path}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt

            lock_file.seek(0)
            if not lock_file.read(1):
                lock_file.seek(0)
                lock_file.write(b"0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def write_config_atomic(path, config):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
