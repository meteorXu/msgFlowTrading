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
from pathlib import Path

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
