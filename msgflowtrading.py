#!/usr/bin/env python3
"""
msgflowtrading.py - 批量并行执行 msgflow 消息拉取与推送
用法: python msgflowtrading.py [interval]
  interval: 每轮执行之间的睡眠秒数（秒）
  不传参数时只执行一次，不睡眠

时间窗口（由 Windows Task Scheduler 触发时机决定）：
  00:00-07:00 → 每 1 小时跑一次（interval=3600s）
  07:00-09:00 → 每 30 分钟跑一次（interval=1800s）
  09:00-15:00 → 每 30 秒跑一次（interval=30s）
  15:00-24:00 → 每 30 分钟跑一次（interval=1800s）
"""
import subprocess
import json
import os
import sys
import time
import concurrent.futures
import threading
import socket
import re
import requests
import ctypes
from ocr_admin_reprocess import run_hourly_admin_ocr_housekeeping as _run_hourly_admin_ocr_housekeeping
from ocr_orphan_reconcile import reconcile_ocr_orphans as _reconcile_ocr_orphans
from pathlib import Path
from urllib.parse import urlparse

IS_WINDOWS = sys.platform == "win32"

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
DEFAULT_WORKER_TIMEOUT_SEC = int(os.environ.get("MSGFLOW_WORKER_TIMEOUT_SEC", "900"))
DEFAULT_MAX_PARALLEL_TASKS = int(os.environ.get("MSGFLOW_MAX_PARALLEL_TASKS", "6"))
OCR_CONSUMER_LEASE = STATE_DIR / "ocr_queue_consumer.lease.json"

_config_lock = threading.Lock()

# Platform identification for logs
_PLATFORM = "Windows" if IS_WINDOWS else "Linux"
_HOSTNAME = socket.gethostname()
_LOG_PREFIX = f"[{_PLATFORM}@{_HOSTNAME}]"

def log(msg):
    """统一日志输出，带平台和主机名标识"""
    print(f"{_LOG_PREFIX} {msg}")

def build_env():
    import os as _os
    npm_bin = Path(r"C:\Users\Administrator\AppData\Local\npm-cache\_npx\8f08eae71a6e4041\node_modules\.bin")
    jq_bin = Path(r"C:\Users\Administrator\AppData\Local\Microsoft\WinGet\Packages\jqlang.jq_Microsoft.Winget.Source_8wekyb3d8bbwe")
    e = _os.environ.copy()
    e["PATH"] = f"{npm_bin};{jq_bin};" + e.get("PATH", "")
    return e

def _send_disable_notify(tid, group_name):
    """Task 被禁用时通知用户"""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        uid = cfg.get("notify_user_id", "")
        if not uid:
            return
        import subprocess
        data = json.dumps({
            "receive_id": uid,
            "msg_type": "text",
            "content": json.dumps({"text": f"⚠️ Task {tid} [{group_name}] 连续10次推送失败，已禁用"}, ensure_ascii=False)
        }, ensure_ascii=False)
        tmp_dir = BASE_DIR
        data_file = tmp_dir / "_notify_disable.json"
        params_file = tmp_dir / "_notify_disable_params.json"
        with open(data_file, "w", encoding="utf-8") as f:
            f.write(data)
        with open(params_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({"receive_id": uid, "msg_type": "text"}, ensure_ascii=False))

        if IS_WINDOWS:
            sub = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-Command",
                 f"& lark-cli im messages send-text --receive-id-type user --receive-id {uid} --content '⚠️ Task {tid} [{group_name}] 连续10次推送失败，已禁用'"],
                capture_output=True, timeout=15
            )
        else:
            sub = subprocess.run(
                ["lark-cli", "im", "messages", "send-text",
                 "--receive-id-type", "user",
                 "--receive-id", uid,
                 "--content", f"⚠️ Task {tid} [{group_name}] 连续10次推送失败，已禁用"],
                capture_output=True, timeout=15
            )
    except Exception as e:
        log(f"[_send_disable_notify] failed: {e}")

def _save_config(cfg):
    """将更新后的配置写回 sync_config.json（原子写入，防并发损坏）"""
    tmp = CONFIG_FILE.with_suffix(".tmp")
    with _config_lock:
        try:
            with open(tmp, "w", encoding="utf-8-sig") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            tmp.replace(CONFIG_FILE)
        except Exception as e:
            log(f"[_save_config] failed: {e}")
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass

def _lark_api_reachable():
    try:
        socket.getaddrinfo("open.feishu.cn", 443)
        return True, ""
    except OSError as exc:
        return False, str(exc)

def _msgflowweb_base_url(cfg):
    ingest_url = str(cfg.get("msgflowweb_ingest_url") or "").strip()
    if "/api/" in ingest_url:
        return ingest_url.split("/api/", 1)[0].rstrip("/")
    parsed = urlparse(ingest_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return ""

def _normalize_chat_entries(value):
    if not value:
        return []
    raw = value
    if isinstance(value, str):
        try:
            raw = json.loads(value)
        except Exception:
            raw = [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []

    entries = []
    seen = set()
    for item in raw:
        if isinstance(item, str):
            chat_id = item.strip()
            entry = chat_id
        elif isinstance(item, dict):
            chat_id = str(item.get("chat_id") or "").strip()
            entry = {k: v for k, v in item.items() if v is not None}
            if chat_id:
                entry["chat_id"] = chat_id
        else:
            continue
        if not chat_id or chat_id in seen:
            continue
        seen.add(chat_id)
        entries.append(entry)
    return entries

def _task_chat_ids(task):
    return _normalize_chat_entries(task.get("chat_ids", []))

def _same_json(a, b):
    return json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(b, ensure_ascii=False, sort_keys=True)

def _normalize_init_time(value):
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("T", " ")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text):
        return f"{text}:00"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return f"{text} 00:00:00"
    return text

def _refresh_tasks_from_msgflowweb(cfg):
    """Merge active Web DB channels into local sync_config tasks.

    Admin-created channels live in msgFlowWeb DB. The local mf* scheduler reads
    sync_config.json, so without this refresh new channels never get fetched.
    """
    base_url = _msgflowweb_base_url(cfg)
    token = str(cfg.get("msgflowweb_ingest_token") or os.environ.get("INGEST_SECRET") or "").strip()
    if not base_url or not token:
        log("[msgflowtrading] skip web channel refresh: msgflowweb base/token missing")
        return False

    # 清理可能残留的旧开关键(0 订阅自动关 OCR 的逻辑已移除,不再使用)。
    cfg.pop("_disable_zero_subscriber_ocr_sync", None)

    try:
        resp = requests.get(
            f"{base_url}/api/internal/channels",
            headers={"Authorization": f"Bearer {token}"},
            timeout=(8, 20),
        )
        if resp.status_code != 200:
            log(f"[msgflowtrading] web channel refresh failed: HTTP {resp.status_code} {resp.text[:120]}")
            return False
        channels = resp.json().get("channels", [])
    except Exception as exc:
        log(f"[msgflowtrading] web channel refresh failed: {exc}")
        return False

    tasks = cfg.setdefault("tasks", [])
    by_uuid = {task.get("channelUuid"): task for task in tasks if task.get("channelUuid")}
    by_name = {task.get("group_name"): task for task in tasks if task.get("group_name")}
    changed = False
    added = 0
    updated = 0

    for channel in channels:
        channel_id = channel.get("id")
        name = channel.get("name")
        chat_ids = _normalize_chat_entries(channel.get("feishuChatIds"))
        if not channel_id or not name or not chat_ids:
            continue

        task = by_uuid.get(channel_id) or by_name.get(name)
        if task is None:
            task = {
                "group_name": name,
                "channelUuid": channel_id,
                "init_time": _normalize_init_time(channel.get("initTime")),
                "chat_ids": chat_ids,
                "webhooks": [],
                "interval_windows": [],
                "enable": True,
                "fail_count": 0,
                "ocr_enabled": bool(channel.get("ocrEnabled", True)),
            }
            tasks.append(task)
            by_uuid[channel_id] = task
            by_name[name] = task
            changed = True
            added += 1
            continue

        task_changed = False
        if task.get("channelUuid") != channel_id:
            task["channelUuid"] = channel_id
            task_changed = True
        if task.get("group_name") != name:
            task["group_name"] = name
            task_changed = True
        if not _same_json(_task_chat_ids(task), chat_ids):
            task["chat_ids"] = chat_ids
            task_changed = True
        if "webhooks" not in task:
            task["webhooks"] = []
            task_changed = True
        if "interval_windows" not in task:
            task["interval_windows"] = []
            task_changed = True
        if "enable" not in task:
            task["enable"] = True
            task_changed = True
        if "fail_count" not in task:
            task["fail_count"] = 0
            task_changed = True
        # Server is the source of truth for the OCR toggle; always reconcile.
        ocr_enabled = bool(channel.get("ocrEnabled", True))
        if task.get("ocr_enabled") != ocr_enabled:
            task["ocr_enabled"] = ocr_enabled
            task_changed = True
        if task_changed:
            changed = True
            updated += 1

    if changed:
        _save_config(cfg)
        log(
            "[msgflowtrading] refreshed channels from web: "
            f"added={added}, updated={updated}"
        )
    else:
        log("[msgflowtrading] web channel refresh: no changes")
    return changed

def reconcile_ocr_orphans():
    _reconcile_ocr_orphans(CONFIG_FILE, _msgflowweb_base_url)


def _lease_is_alive(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        pid = int(data.get("ownerPid") or 0)
        if not bool(data.get("owner")) or float(data.get("expiresAtTs") or 0) <= time.time():
            return False
        if pid <= 0:
            return False

        if IS_WINDOWS:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        else:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
    except Exception:
        return False


def _resolve_ocr_queue_consumer_count(cfg):
    for candidate in (
        os.environ.get("OCR_QUEUE_CONSUMER_COUNT"),
        (cfg or {}).get("ocr_queue_consumer_count"),
    ):
        if candidate in (None, ""):
            continue
        try:
            parsed = int(candidate)
        except Exception:
            continue
        if parsed > 0:
            return parsed
    return 1


def _ocr_consumer_lock_id(index, count):
    if count <= 1:
        return "ocr_queue_consumer"
    return f"ocr_queue_consumer_{index + 1:02d}of{count:02d}"


def _ocr_consumer_lease_path(index, count):
    if count <= 1:
        return OCR_CONSUMER_LEASE
    return STATE_DIR / f"{_ocr_consumer_lock_id(index, count)}.lease.json"


def ensure_ocr_queue_consumers(cfg):
    count = _resolve_ocr_queue_consumer_count(cfg)
    started = 0

    python_exe = sys.executable
    today = time.strftime("%Y-%m-%d")
    log_dir = BASE_DIR / "logs"
    log_dir.mkdir(exist_ok=True)
    for index in range(count):
        lease_path = _ocr_consumer_lease_path(index, count)
        if _lease_is_alive(lease_path):
            continue

        if count <= 1:
            log_file = log_dir / f"ocr_queue_consumer_{today}.log"
        else:
            log_file = log_dir / f"ocr_queue_consumer_{today}_{index + 1:02d}of{count:02d}.log"
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["OCR_QUEUE_CONSUMER_COUNT"] = str(count)
        env["OCR_QUEUE_CONSUMER_INDEX"] = str(index)
        creationflags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
        for attr in (
            "DETACHED_PROCESS",
            "CREATE_NEW_PROCESS_GROUP",
            "CREATE_BREAKAWAY_FROM_JOB",
        ):
            creationflags |= int(getattr(subprocess, attr, 0))

        with open(log_file, "a", encoding="utf-8") as f:
            subprocess.Popen(
                [python_exe, str(BASE_DIR / "ocr_queue_consumer.py")],
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                cwd=str(BASE_DIR),
                env=env,
                creationflags=creationflags,
                close_fds=True,
            )
        log(f"[msgflowtrading] started OCR queue consumer shard={index + 1}/{count}")
        started += 1
    return started


def run_worker(tid, group_name, task):
    """单 worker：调用原生 msgflow_worker 模块处理，输出写入 per-task 独立日志"""
    python_exe = sys.executable

    # Per-task log file: logs/task_{tid}_{date}.log
    today = time.strftime("%Y-%m-%d")
    log_dir = BASE_DIR / "logs"
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / f"task_{tid}_{today}.log"

    # Append header to task log (use 'a' to avoid truncating existing content)
    ymd_hms = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"=== Task {tid} [{group_name}] start {ymd_hms} ===\n")

    # Redirect stdout/stderr to log file (append mode)
    with open(log_file, "a", encoding="utf-8") as f:
        proc = subprocess.Popen(
            [python_exe, str(BASE_DIR / "msgflow_worker.py"), str(tid)],
            stdout=f, stderr=subprocess.STDOUT,
            cwd=str(BASE_DIR),
            creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
        )
        worker_timeout = int(task.get("worker_timeout_sec") or DEFAULT_WORKER_TIMEOUT_SEC)
        try:
            proc.wait(timeout=worker_timeout)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            exit_code = -1
            f.write(f"[{ymd_hms}] Worker killed after {worker_timeout}s timeout\n")

    # Read back output for batch-level fail_count analysis
    output = log_file.read_text(encoding="utf-8", errors="replace")

    # Append footer
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"=== Task {tid} [{group_name}] exit={exit_code} ===\n")

    return tid, group_name, exit_code, output

def run_batch(interval):
    """并行跑完全部 task，失败计数达到 10 则禁用该 task"""
    with open(CONFIG_FILE, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    tasks = cfg["tasks"]
    try:
        started = ensure_ocr_queue_consumers(cfg)
        if started:
            log(f"[msgflowtrading] OCR queue consumers started={started}")
    except Exception as exc:
        log(f"[msgflowtrading] ensure OCR consumers failed: {exc}")
    try:
        admin_reocr = _run_hourly_admin_ocr_housekeeping(CONFIG_FILE, _msgflowweb_base_url)
        if not admin_reocr.get("skipped"):
            log(f"[msgflowtrading] admin OCR housekeeping: {admin_reocr}")
    except Exception as exc:
        log(f"[msgflowtrading] admin OCR housekeeping failed: {exc}")

    reachable, reason = _lark_api_reachable()
    if not reachable:
        log(f"[msgflowtrading] Lark API DNS unavailable, skip batch without touching cursors: {reason}")
        return []

    # 初始化：每个 task 确保有 enable 和 fail_count 字段
    for t in tasks:
        if "enable" not in t:
            t["enable"] = True
        if "fail_count" not in t:
            t["fail_count"] = 0

    results = []
    skipped = []

    # 先收集需要跑的 task（跳过 disabled）
    pending = []
    for i, t in enumerate(tasks):
        if not t.get("enable", True):
            skipped.append((i+1, t["group_name"]))
            log(f"[msgflowtrading] Task {i+1} [{t['group_name']}] disabled, skipped")
        else:
            pending.append((i+1, t))

    # 并行执行
    max_parallel = int(cfg.get("max_parallel_tasks") or DEFAULT_MAX_PARALLEL_TASKS)
    max_workers = max(1, min(len(pending), max_parallel)) if pending else 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(run_worker, tid, t["group_name"], t): (tid, t)
            for tid, t in pending
        }
        for future in concurrent.futures.as_completed(futures):
            tid, task = futures[future]
            group_name = task["group_name"]
            try:
                tid, group_name, code, output = future.result()
                results.append((tid, group_name, code, output))
                log(f"[msgflowtrading] Task {tid} [{group_name}] exit={code}")
            except Exception as e:
                log(f"[msgflowtrading] Task {tid} [{group_name}] ERROR: {e}")
                results.append((tid, group_name, -1, str(e)))

    summary = {
        "fetched": 0,
        "pushed": 0,
        "push_failed": 0,
        "ingested": 0,
        "ingest_skipped": 0,
        "ocr_success": 0,
        "ocr_failed": 0,
        "quota_blocked": 0,
    }
    for _, _, _, output in results:
        summary["fetched"] += output.count("__FETCHED__")
        summary["pushed"] += output.count("__PUSH_OK__")
        summary["push_failed"] += output.count("__PUSH_FAIL__")
        summary["ocr_success"] += output.count("success provider=siliconflow")
        summary["quota_blocked"] += output.count("siliconflow breaker pause armed")
        for new_count, skip_count in re.findall(r"msgflowweb\s+(\d+)\s+new,\s+(\d+)\s+skip", output):
            summary["ingested"] += int(new_count)
            summary["ingest_skipped"] += int(skip_count)
        for _, errors in re.findall(r"BATCH SUMMARY.*?success=(\d+)\s+error=(\d+)", output):
            summary["ocr_failed"] += int(errors)

    log(
        "__BATCH_SUMMARY__ "
        + " ".join(f"{key}={value}" for key, value in summary.items())
    )
    if pending and summary["pushed"] == 0 and summary["ingested"] == 0:
        log("[WATCHDOG] no PUSH_OK or INGEST_NEW in this batch")

    # 分析每条 output，更新 fail_count / enable
    for tid, group_name, code, output in results:
        # 找到对应 task（按 tid 索引）
        task = tasks[tid - 1] if tid <= len(tasks) else None
        if not task:
            continue

        pushed_ok = "__PUSH_OK__" in output
        pushed_fail = "__PUSH_FAIL__" in output

        if pushed_ok:
            # 有消息推送成功，重置 fail_count，enable=true
            task["fail_count"] = 0
            if not task.get("enable", True):
                task["enable"] = True
                log(f"[msgflowtrading] Task {tid} [{group_name}] 恢复启用 (fail_count=0)")
        elif pushed_fail:
            # 有消息推送失败（但task本身没崩），累加 fail_count
            task["fail_count"] = task.get("fail_count", 0) + 1
            fc = task["fail_count"]
            if fc >= 10:
                task["enable"] = False
                log(f"[msgflowtrading] Task {tid} [{group_name}] 连续{fc}次失败，已禁用")
                _send_disable_notify(tid, group_name)
            else:
                log(f"[msgflowtrading] Task {tid} [{group_name}] fail_count={fc} (10次后禁用)")
        # else: worker 崩了（code!=0），由 send_notify 处理，fail_count 不累加

    # 写回配置文件
    _save_config(cfg)

    log(f"[msgflowtrading] Batch done. skipped={len(skipped)}, ran={len(results)}, max_workers={max_workers}, interval={interval}s")
    return results

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--refresh-channels":
        with open(CONFIG_FILE, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        _refresh_tasks_from_msgflowweb(cfg)
        return

    if len(sys.argv) > 1 and sys.argv[1] == "--cleanup-zombies":
        # Drop attempts>=100 OCR entries from all channel outboxes.
        # Intended for the daily reset program; cheap to run elsewhere too.
        from state_store import cleanup_zombie_ocr_outboxes
        cleanup_zombie_ocr_outboxes()
        return

    if len(sys.argv) > 1 and sys.argv[1] == "--reconcile-orphans":
        # 日切对账:把 DB=pending 但不在任何 outbox 的孤儿图重新入队;过期的标 failed。
        # Intended for the daily reset program (reset_init_time.ps1).
        reconcile_ocr_orphans()
        return

    interval = None
    if len(sys.argv) > 1:
        try:
            interval = int(sys.argv[1])
        except ValueError:
            log(f"[msgflowtrading] Invalid interval: {sys.argv[1]}")
            sys.exit(1)

    # Run exactly one batch and exit.
    # Sleep and re-trigger logic is handled by the Task Scheduler + PowerShell wrapper.
    run_batch(interval)

if __name__ == "__main__":
    main()
