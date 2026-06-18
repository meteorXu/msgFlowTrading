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
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
DEFAULT_WORKER_TIMEOUT_SEC = int(os.environ.get("MSGFLOW_WORKER_TIMEOUT_SEC", "900"))
DEFAULT_MAX_PARALLEL_TASKS = int(os.environ.get("MSGFLOW_MAX_PARALLEL_TASKS", "6"))

_config_lock = threading.Lock()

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
        sub = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-Command",
             f"& lark-cli im messages send-text --receive-id-type user --receive-id {uid} --content '⚠️ Task {tid} [{group_name}] 连续10次推送失败，已禁用'"],
            capture_output=True, timeout=15
        )
    except Exception as e:
        print(f"[_send_disable_notify] failed: {e}")

def _save_config(cfg):
    """将更新后的配置写回 sync_config.json（原子写入，防并发损坏）"""
    tmp = CONFIG_FILE.with_suffix(".tmp")
    with _config_lock:
        try:
            with open(tmp, "w", encoding="utf-8-sig") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            tmp.replace(CONFIG_FILE)
        except Exception as e:
            print(f"[_save_config] failed: {e}")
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
        print("[msgflowtrading] skip web channel refresh: msgflowweb base/token missing")
        return False

    disable_zero_subscriber_ocr = bool(cfg.pop("_disable_zero_subscriber_ocr_sync", False))

    try:
        params = {"disableZeroSubscriberOcr": "1"} if disable_zero_subscriber_ocr else None
        resp = requests.get(
            f"{base_url}/api/internal/channels",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=(8, 20),
        )
        if resp.status_code != 200:
            print(f"[msgflowtrading] web channel refresh failed: HTTP {resp.status_code} {resp.text[:120]}")
            return False
        channels = resp.json().get("channels", [])
    except Exception as exc:
        print(f"[msgflowtrading] web channel refresh failed: {exc}")
        return False

    tasks = cfg.setdefault("tasks", [])
    by_uuid = {task.get("channelUuid"): task for task in tasks if task.get("channelUuid")}
    by_name = {task.get("group_name"): task for task in tasks if task.get("group_name")}
    changed = False
    added = 0
    updated = 0
    auto_disabled = 0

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
        if not ocr_enabled and int(channel.get("subscriberCount") or 0) <= 0:
            auto_disabled += 1
        if task_changed:
            changed = True
            updated += 1

    if changed:
        _save_config(cfg)
        print(
            "[msgflowtrading] refreshed channels from web: "
            f"added={added}, updated={updated}, zero_subscriber_ocr_disabled={auto_disabled}"
        )
    else:
        print(
            "[msgflowtrading] web channel refresh: no changes"
            f" (zero_subscriber_ocr_disabled={auto_disabled})"
        )
    return changed

def reconcile_ocr_orphans():
    """日切对账:修复 OCR 孤儿图(DB=pending+空 但不在任何本地 outbox → worker 永不重试)。

    成因:DB 的 ocrStatus 与本地 outbox 是两套非原子账本,会脱钩——僵尸丢弃
    (attempts>=100 踢出 outbox 但不回写 DB)或进程中途被杀(DB 已 pending、outbox 条目
    落空)都会造孤儿。worker 只扫 outbox、不扫 DB,孤儿就永久挂 pending。

    本对账:向 web 取 pending+空 清单 → 近 OCR_ORPHAN_RECOVER_DAYS 天内且不在 outbox 的,按
    channel name 映射 channelUuid 重新入队(attempts=0,给它一次"用修复后路由重试"的机会);
    超窗口仍卡着的(多半飞书图已过期、下不动)回调 web 标 failed,避免每天重复扫。

    窗口取较大值(14 天):能救的图首次入队即恢复,与图龄无关;窗口只决定"还没救回的图到
    多老才放弃",所以宁可大些,别让老图没拿到一次重试机会就被判死。

    刻意只放日切子任务,不进每轮启动(每 N 秒一次,补救类应低频)。
    """
    from msgflow_worker import _enqueue_ocr_retry_entries
    from state_store import load_ocr_retry_outbox

    recover_days = int(os.environ.get("OCR_ORPHAN_RECOVER_DAYS") or 14)
    with open(CONFIG_FILE, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    base_url = _msgflowweb_base_url(cfg)
    token = str(cfg.get("msgflowweb_ingest_token") or os.environ.get("INGEST_SECRET") or "").strip()
    if not base_url or not token:
        print("[reconcile] skip: msgflowweb base/token missing")
        return

    try:
        resp = requests.get(
            f"{base_url}/api/internal/ocr-orphans",
            headers={"Authorization": f"Bearer {token}"},
            timeout=(8, 30),
        )
        if resp.status_code != 200:
            print(f"[reconcile] fetch orphans failed: HTTP {resp.status_code} {resp.text[:120]}")
            return
        orphans = resp.json().get("orphans", [])
    except Exception as exc:
        print(f"[reconcile] fetch orphans failed: {exc}")
        return

    if not orphans:
        print("[reconcile] no pending orphans")
        return

    # name -> channelUuid:本地 sync_config 决定 outbox 文件名。注意老任务的
    # channelUuid 与 web Channel.id 不一定相等,所以必须按 name 映射(不是 channelId)。
    name2uuid = {
        t.get("group_name"): t.get("channelUuid")
        for t in cfg.get("tasks", []) if t.get("group_name") and t.get("channelUuid")
    }

    # UTC 日期串比较,避免引入 datetime 依赖(web 返回的 createdAt 也是 UTC)。
    cutoff_date = time.strftime("%Y-%m-%d", time.gmtime(time.time() - recover_days * 86400))

    by_uuid = {}          # channelUuid -> [入队条目]
    outbox_seen = {}      # channelUuid -> 已在 outbox 的 imageKey 集合(避免重置在途 attempts)
    expired_keys = []     # 超窗口 → 标 failed
    no_uuid = 0

    for o in orphans:
        ik = o.get("imageKey")
        mid = o.get("feishuMsgId")
        name = o.get("channelName")
        created = str(o.get("createdAt") or "")
        if not ik or not mid:
            continue
        created_date = created[:10]  # "YYYY-MM-DD";解析不出时为空串 → 视为旧图保守标 failed
        if not created_date or created_date < cutoff_date:
            expired_keys.append(ik)
            continue
        uuid = name2uuid.get(name)
        if not uuid:
            no_uuid += 1
            continue
        if uuid not in outbox_seen:
            outbox_seen[uuid] = {
                e.get("imageKey") for e in load_ocr_retry_outbox(uuid) if isinstance(e, dict)
            }
        if ik in outbox_seen[uuid]:
            continue  # 已在队列(可能正在重试),不动它
        by_uuid.setdefault(uuid, []).append({
            "feishuMsgId": mid,
            "messageId": mid,
            "imageKey": ik,
            "content": str(o.get("content") or "[图片]")[:200],
            "createdAt": created,
            "attempts": 0,
        })
        outbox_seen[uuid].add(ik)

    enq_total = 0
    for uuid, entries in by_uuid.items():
        _enqueue_ocr_retry_entries(uuid, entries)
        enq_total += len(entries)

    failed_total = 0
    if expired_keys:
        try:
            r = requests.post(
                f"{base_url}/api/internal/ocr-orphans",
                headers={"Authorization": f"Bearer {token}"},
                json={"imageKeys": expired_keys},
                timeout=(8, 30),
            )
            if r.status_code == 200:
                failed_total = r.json().get("updated", 0)
            else:
                print(f"[reconcile] mark-failed failed: HTTP {r.status_code} {r.text[:120]}")
        except Exception as exc:
            print(f"[reconcile] mark-failed failed: {exc}")

    print(
        f"[reconcile] orphans={len(orphans)} re-enqueued={enq_total} "
        f"marked_failed={failed_total} no_uuid_skip={no_uuid} recover_days={recover_days}"
    )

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
            creationflags=subprocess.CREATE_NO_WINDOW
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

    reachable, reason = _lark_api_reachable()
    if not reachable:
        print(f"[msgflowtrading] Lark API DNS unavailable, skip batch without touching cursors: {reason}")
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
            print(f"[msgflowtrading] Task {i+1} [{t['group_name']}] disabled, skipped")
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
                print(f"[msgflowtrading] Task {tid} [{group_name}] exit={code}")
            except Exception as e:
                print(f"[msgflowtrading] Task {tid} [{group_name}] ERROR: {e}")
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
        summary["ocr_success"] += output.count("success provider=minimax")
        summary["quota_blocked"] += output.count("usage limit exceeded") + output.count("quota pause active")
        for new_count, skip_count in re.findall(r"msgflowweb\s+(\d+)\s+new,\s+(\d+)\s+skip", output):
            summary["ingested"] += int(new_count)
            summary["ingest_skipped"] += int(skip_count)
        for _, errors in re.findall(r"BATCH SUMMARY.*?success=(\d+)\s+error=(\d+)", output):
            summary["ocr_failed"] += int(errors)

    print(
        "__BATCH_SUMMARY__ "
        + " ".join(f"{key}={value}" for key, value in summary.items())
    )
    if pending and summary["pushed"] == 0 and summary["ingested"] == 0:
        print("[WATCHDOG] no PUSH_OK or INGEST_NEW in this batch")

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
                print(f"[msgflowtrading] Task {tid} [{group_name}] 恢复启用 (fail_count=0)")
        elif pushed_fail:
            # 有消息推送失败（但task本身没崩），累加 fail_count
            task["fail_count"] = task.get("fail_count", 0) + 1
            fc = task["fail_count"]
            if fc >= 10:
                task["enable"] = False
                print(f"[msgflowtrading] Task {tid} [{group_name}] 连续{fc}次失败，已禁用")
                _send_disable_notify(tid, group_name)
            else:
                print(f"[msgflowtrading] Task {tid} [{group_name}] fail_count={fc} (10次后禁用)")
        # else: worker 崩了（code!=0），由 send_notify 处理，fail_count 不累加

    # 写回配置文件
    _save_config(cfg)

    print(f"[msgflowtrading] Batch done. skipped={len(skipped)}, ran={len(results)}, max_workers={max_workers}, interval={interval}s")
    return results

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--refresh-channels":
        with open(CONFIG_FILE, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        cfg["_disable_zero_subscriber_ocr_sync"] = True
        _refresh_tasks_from_msgflowweb(cfg)
        return

    if len(sys.argv) > 1 and sys.argv[1] == "--cleanup-zombies":
        # Drop attempts>=100 OCR entries from all channel outboxes.
        # Intended for the daily reset program; cheap to run elsewhere too.
        from msgflow_worker import _cleanup_zombie_ocr_outboxes
        _cleanup_zombie_ocr_outboxes()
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
            print(f"[msgflowtrading] Invalid interval: {sys.argv[1]}")
            sys.exit(1)

    # Run exactly one batch and exit.
    # Sleep and re-trigger logic is handled by the Task Scheduler + PowerShell wrapper.
    run_batch(interval)

if __name__ == "__main__":
    main()
