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
from channel_config_sync import (
    config_file_lock,
    merge_admin_tasks,
    merge_runtime_task_state,
    write_config_atomic,
)
from ocr_admin_reprocess import run_hourly_admin_ocr_housekeeping as _run_hourly_admin_ocr_housekeeping
from ocr_orphan_reconcile import reconcile_ocr_orphans as _reconcile_ocr_orphans
from poll_tier import (
    POLL_TIERS,
    normalize_poll_tier,
    task_poll_tier,
)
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
    with _config_lock, config_file_lock(CONFIG_FILE):
        try:
            write_config_atomic(CONFIG_FILE, cfg)
        except Exception as e:
            log(f"[_save_config] failed: {e}")

def _save_runtime_task_state(batch_cfg):
    """Persist batch counters without overwriting concurrently synced channels."""
    with _config_lock, config_file_lock(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, encoding="utf-8-sig") as stream:
                latest_cfg = json.load(stream)
            merge_runtime_task_state(latest_cfg, batch_cfg)
            write_config_atomic(CONFIG_FILE, latest_cfg)
        except Exception as e:
            log(f"[_save_runtime_task_state] failed: {e}")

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

def _same_json(left, right):
    return json.dumps(left, ensure_ascii=False, sort_keys=True) == json.dumps(
        right, ensure_ascii=False, sort_keys=True
    )

def _sync_auth_headers(cfg):
    """Web Admin 频道同步接口的鉴权头。

    /api/admin/channels/sync 自 2026-11-03 起要求 Bearer 凭据
    （MSGFLOWTRADING_SYNC_TOKEN 或 INGEST_SECRET）。之前这里没带头，
    刷新一直在 401 上静默失败 —— 频道列表改了也不会生效。
    """
    token = str(os.environ.get("INGEST_SECRET") or "").strip()
    if not token and isinstance(cfg, dict):
        token = str(cfg.get("msgflowweb_ingest_token") or "").strip()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def _refresh_tasks_from_msgflowweb(cfg):
    """Refresh the authoritative task list from Web Admin without restarting."""
    base_url = _msgflowweb_base_url(cfg)
    if not base_url:
        log("[msgflowtrading] skip web channel refresh: ingest base URL missing")
        return False

    try:
        response = requests.get(
            f"{base_url}/api/admin/channels/sync",
            headers=_sync_auth_headers(cfg),
            timeout=(8, 20),
        )
        response.raise_for_status()
        data = response.json()
        web_tasks = data.get("tasks") if isinstance(data, dict) else None
        if not isinstance(web_tasks, list):
            raise ValueError("Web channel sync response is missing a tasks list")
    except Exception as exc:
        log(f"[msgflowtrading] web channel refresh failed: {exc}")
        return False

    try:
        with _config_lock, config_file_lock(CONFIG_FILE):
            with open(CONFIG_FILE, encoding="utf-8-sig") as stream:
                latest_cfg = json.load(stream)
            previous_tasks = latest_cfg.get("tasks", [])
            merge_admin_tasks(latest_cfg, web_tasks)
            changed = not _same_json(previous_tasks, latest_cfg["tasks"])
            if changed:
                write_config_atomic(CONFIG_FILE, latest_cfg)
    except Exception as exc:
        log(f"[msgflowtrading] web channel config write failed: {exc}")
        return False

    log(
        "[msgflowtrading] web channel refresh: "
        f"tasks={len(web_tasks)}, changed={changed}"
    )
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


class _ThreadOutput:
    """按线程捕获 stdout。

    批处理汇要是解析 worker 的输出标记算出来的（__FETCHED__ / __PUSH_OK__ /
    msgflowweb N new, M skip …）。改成进程内并行后，多个任务的输出会交错，
    所以按线程分开收集。

    没在捕获中的线程照常写到真正的 stdout。
    """

    def __init__(self, real):
        self._real = real
        self._local = threading.local()

    def start(self):
        self._local.buffer = []

    def stop(self):
        buffer = getattr(self._local, "buffer", None)
        self._local.buffer = None
        return "".join(buffer) if buffer is not None else ""

    def write(self, data):
        buffer = getattr(self._local, "buffer", None)
        if buffer is None:
            self._real.write(data)
        else:
            buffer.append(data)

    def flush(self):
        self._real.flush()

    def isatty(self):
        return False

    def reconfigure(self, *args, **kwargs):
        # 有些模块在 import 时会调 sys.stdout.reconfigure(...)，
        # 代理必须把它转给真正的 stdout，否则 import 直接炸。
        return self._real.reconfigure(*args, **kwargs)


OUTPUT = _ThreadOutput(sys.stdout)
sys.stdout = OUTPUT


def run_worker(tid, group_name, task, cfg, filters, notify_user_id):
    """单 worker：**进程内**调用 msgflow_worker 处理，输出写入 per-task 独立日志。

    以前这里是 spawn 一个 python 解释器跑 msgflow_worker.py <tid>。
    98 个频道就是 98 次解释器启动（每次约 0.22s CPU、150MB 内存）——
    在 2 核 / 1.9GB 的机器上，这是采集侧最大的单项开销，也是负载长期
    跑在 9 以上的原因。

    现在直接调用同一个模块里的 run_task()，输出按线程捕获后仍然写进
    per-task 日志（排障时还是按频道看）。
    """
    import msgflow_worker

    today = time.strftime("%Y-%m-%d")
    log_dir = BASE_DIR / "logs"
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / f"task_{tid}_{today}.log"

    ymd_hms = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"=== Task {tid} [{group_name}] start {ymd_hms} ===\n")

    OUTPUT.start()
    try:
        exit_code = msgflow_worker.run_task(
            tid, task, cfg, filters=filters, notify_user_id=notify_user_id
        )
    except Exception as exc:  # 兜底：单任务崩了不能带倒整批
        import traceback
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:500]
        exit_code = 1
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{ymd_hms}] Task crashed in-process: {type(exc).__name__}: {exc}\n{tb}\n")
    finally:
        output = OUTPUT.stop()

    with open(log_file, "a", encoding="utf-8") as f:
        f.write(output)
        f.write(f"=== Task {tid} [{group_name}] exit={exit_code} ===\n")

    return tid, group_name, exit_code, output


def summarize_worker_output(outputs):
    summary = {
        "fetched": 0,
        "pushed": 0,
        "push_failed": 0,
        "push_attempted": 0,
        "push_skipped": 0,
        "ingested": 0,
        "ingest_skipped": 0,
        "ocr_success": 0,
        "ocr_failed": 0,
        "quota_blocked": 0,
    }
    for output in outputs:
        summary["fetched"] += output.count("__FETCHED__")
        summary["pushed"] += output.count("__PUSH_OK__")
        summary["push_failed"] += output.count("__PUSH_FAIL__")
        summary["push_skipped"] += output.count("__PUSH_SKIP__")
        summary["ingested"] += sum(
            int(new_count)
            for new_count, _ in re.findall(r"msgflowweb\s+(\d+)\s+new,\s+(\d+)\s+skip", output)
        )
        summary["ingest_skipped"] += sum(
            int(skip_count)
            for _, skip_count in re.findall(r"msgflowweb\s+(\d+)\s+new,\s+(\d+)\s+skip", output)
        )
        summary["ocr_success"] += output.count("success provider=siliconflow")
        summary["quota_blocked"] += output.count("siliconflow breaker pause armed")
        summary["ocr_failed"] += sum(
            int(errors)
            for _, errors in re.findall(r"BATCH SUMMARY.*?success=(\d+)\s+error=(\d+)", output)
        )

    # Delivery markers are emitted per webhook card paragraph, not per source message.
    summary["push_attempted"] = summary["pushed"] + summary["push_failed"]
    return summary


def run_batch(interval, lane=None):
    """并行跑完指定档位的 task，失败计数达到 10 则禁用该 task

    lane=None 表示跑全部档位（兼容旧调用方式）。
    指定 lane 时只跑该档位的 task —— 三条档位通道各自独立跑批，
    慢速档再慢也不会占住高频档的并行槽位。
    """
    batch_started = time.time()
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
    other_lane = []

    # 先收集需要跑的 task（跳过 disabled，以及不属于本档位的）
    # tid 始终是 task 在原始列表里的 1-based 下标 —— 后面更新 fail_count 时
    # 要靠它回到 tasks[tid-1]，过滤不能改这个编号。
    pending = []
    for i, t in enumerate(tasks):
        if not t.get("enable", True):
            skipped.append((i+1, t["group_name"]))
            log(f"[msgflowtrading] Task {i+1} [{t['group_name']}] disabled, skipped")
            continue
        if lane is not None and task_poll_tier(t) != lane:
            other_lane.append((i+1, t["group_name"]))
            continue
        pending.append((i+1, t))

    # 并行执行
    #
    # 关于并发：max_parallel_tasks 默认是「每档」的并行度，但每档可以单独配
    # max_parallel_tasks_<档位>。
    #
    # 快讯档要的就是低延迟，它的频道少、批次短，值得给更高的并行度：
    # 15 个频道、4 路并行 = 4 个波次 ≈ 4.2 秒一轮，间隔设 3 秒也追不上；
    # 8 路并行 = 2 个波次 ≈ 2.2 秒，才真的进得了 3 秒。
    #
    # 真正的调用速率由 lark_rate_limit 的跨进程令牌桶兜着（默认 15 次/秒，
    # 远低于官方 1000 次/分钟），所以这里的并行度只影响延迟，不影响是否超限。
    lane_parallel_key = f"max_parallel_tasks_{lane}" if lane else "max_parallel_tasks"
    max_parallel = int(
        cfg.get(lane_parallel_key)
        or cfg.get("max_parallel_tasks")
        or DEFAULT_MAX_PARALLEL_TASKS
    )
    max_workers = max(1, min(len(pending), max_parallel)) if pending else 1
    filters = cfg.get("global_filters", {})
    notify_user_id = cfg.get("notify_user_id") or []
    if isinstance(notify_user_id, str):
        notify_user_id = [notify_user_id]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(
                run_worker, tid, t["group_name"], t, cfg, filters, notify_user_id
            ): (tid, t)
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

    summary = summarize_worker_output(output for _, _, _, output in results)
    # 墙钟时间是判断"这一轮能不能跟得上间隔"的关键指标：
    # 实际周期 = max(配置的间隔, 本轮墙钟)。墙钟远大于间隔时，
    # 调度器会连轴转，配置也就失去意义了。
    summary["wall_ms"] = int((time.time() - batch_started) * 1000)
    summary["lane"] = lane or "all"
    summary["queued"] = len(pending)

    log(
        "__BATCH_SUMMARY__ "
        + " ".join(f"{key}={value}" for key, value in summary.items())
    )
    if pending and summary["pushed"] == 0 and summary["ingested"] == 0:
        log(
            "[WATCHDOG] no successful webhook delivery or message ingest in this batch "
            f"(push_attempted={summary['push_attempted']}, push_skipped={summary['push_skipped']})"
        )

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
    _save_runtime_task_state(cfg)

    log(
        f"[msgflowtrading] Batch done. lane={lane or 'all'}, "
        f"skipped={len(skipped)}, other_lane={len(other_lane)}, ran={len(results)}, "
        f"max_workers={max_workers}, interval={interval}s, "
        f"wall={summary['wall_ms']}ms"
    )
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
    lane = None
    args = sys.argv[1:]
    # --lane fast|normal|slow —— 只跑该档位的 task。
    # 不带 --lane 时跑全部（保持旧的单批行为）。
    if "--lane" in args:
        pos = args.index("--lane")
        if pos + 1 >= len(args):
            log("[msgflowtrading] --lane 需要一个参数: fast|normal|slow")
            sys.exit(1)
        lane = normalize_poll_tier(args[pos + 1])
        if args[pos + 1].strip().lower() not in POLL_TIERS:
            log(f"[msgflowtrading] Unknown lane: {args[pos + 1]} (fallback to {lane})")
        args = args[:pos] + args[pos + 2:]

    for arg in args:
        try:
            interval = int(arg)
        except ValueError:
            log(f"[msgflowtrading] Invalid interval: {arg}")
            sys.exit(1)

    # Run exactly one batch and exit.
    # Sleep and re-trigger logic is handled by the Task Scheduler + PowerShell wrapper.
    run_batch(interval, lane=lane)

if __name__ == "__main__":
    main()
