#!/usr/bin/env python3
"""Dynamic interval worker that fetches messages based on configurable interval from admin settings.

分档调度（2026-11-04）
======================
此前这里只有一个全局定时器：每一轮 spawn 一个 msgflowtrading.py，跑完全部 task。
频道数涨到近百个之后，一轮的墙钟时间线性增长 —— 实际周期变成
``max(配置的间隔, 一轮墙钟)``，配置的 15 秒早已不是真实值；最急的频道
（7×24 快讯）只能等整轮跑完。

现在按「拉取档位」拆成三条独立通道：

    fast    高频/重要频道，独立定时器（默认 15s）
    normal  绝大多数频道（默认沿用 fetch_interval_seconds）
    slow    研报/中长线等不依赖时效的频道（默认 60s）

每条通道是一个独立的线程，各自 spawn 自己的批处理进程、各自的并行池。
慢速档再慢也不会占住高频档的并行槽位 —— 这是分档的全部意义。

一个频道属于哪一档，由 Web Admin 的频道管理里设置，采集侧通过
/api/admin/channels/sync 拿到的 poll_tier 字段决定。
"""

import os
import signal
import subprocess
import sys
import threading
import time
import json
from pathlib import Path
from urllib.parse import urlparse

import requests

from channel_config_sync import config_file_lock, merge_admin_tasks, write_config_atomic
from poll_tier import (
    DEFAULT_POLL_TIER_INTERVALS,
    LEGACY_INTERVAL_KEY,
    POLL_TIERS,
    count_tasks_by_tier,
    resolve_poll_tier_intervals,
)

BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"
STATE_DIR.mkdir(exist_ok=True)
MSGFLOW_SCRIPT = BASE_DIR / "msgflowtrading.py"
SYNC_CONFIG_FILE = BASE_DIR / "sync_config.json"
API_BASE = os.environ.get("MSGFLOW_API_BASE", "https://msgflow.vip")
SETTINGS_API = f"{API_BASE}/api/internal/settings/fetch-interval"
RUNTIME_STATS_API = f"{API_BASE}/api/internal/settings/runtime-stats"
CHANNELS_SYNC_API = f"{API_BASE}/api/admin/channels/sync"
DEFAULT_INTERVAL = 300  # 5 minutes default
# 多久重读一次调度配置。间隔是配好就不太动的参数，一天一次足够 ——
# 每天一次的开销可以忽略，也不必为了"万一改了"去打接口。
# 想立刻生效：kill -HUP <pid>（见 reload_event）。
CONFIG_CHECK_INTERVAL = 85200  # ≈23.7 小时
# 单批次的兜底超时。超时会把整棵进程树杀掉，避免留下还在写 cursor 的孤儿 worker。
BATCH_TIMEOUT_SEC = int(os.environ.get("MSGFLOW_BATCH_TIMEOUT_SEC", "600"))
IS_WINDOWS = sys.platform == "win32"

# 重读配置的触发器。日常靠 CONFIG_CHECK_INTERVAL（一天一次），
# 需要立刻生效时给进程发 SIGHUP 就能马上重读，不必等一天。
reload_event = threading.Event()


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


def get_scheduling_settings(current=None, etag=None):
    """Fetch scheduler settings, retaining the last good values on errors.

    返回 (各档间隔, etag)。读取失败时保留上一次的值 —— 一次网络抖动不该
    让整条采集停摆。
    """
    token = get_ingest_token()
    if not token:
        print("[Worker] Settings API credential is not configured; retaining current intervals", flush=True)
        return current or dict(DEFAULT_POLL_TIER_INTERVALS), etag

    headers = {"Authorization": f"Bearer {token}"}
    if etag:
        headers["If-None-Match"] = etag

    try:
        response = requests.get(SETTINGS_API, headers=headers, timeout=10)
        if response.status_code == 304:
            return current or dict(DEFAULT_POLL_TIER_INTERVALS), response.headers.get("ETag", etag)

        if response.status_code == 200:
            payload = response.json()
            settings = payload.get("fetch_intervals")
            if not isinstance(settings, dict):
                # 旧接口只回一个 fetch_interval_seconds —— 三个档位都按它算，
                # 保证还没配分档的实例行为不变。
                legacy = payload.get(LEGACY_INTERVAL_KEY)
                try:
                    legacy_value = int(legacy)
                except (TypeError, ValueError):
                    legacy_value = 0
                if legacy_value > 0:
                    settings = {tier: legacy_value for tier in POLL_TIERS}
            if isinstance(settings, dict):
                intervals = resolve_poll_tier_intervals(settings)
                print(f"[Worker] Intervals: " + " ".join(f"{k}={v}s" for k, v in intervals.items()), flush=True)
                return intervals, response.headers.get("ETag", etag)
            print("[Worker] Invalid scheduler settings; retaining current intervals", flush=True)
    except Exception as e:
        print(f"[Worker] Failed to fetch settings: {e}", flush=True)
    return current or dict(DEFAULT_POLL_TIER_INTERVALS), etag


def fetch_runtime_secrets():
    """从 Web 拉后台配置的运行时密钥（MiniMax key / OCR 端点），落到本地文件。

    管理后台 /admin/settings 里改完 key，采集端不用改服务器上的 systemd unit
    就能跟着换 —— 这份文件由 OCR 侧直接读。
    """
    token = get_ingest_token()
    if not token:
        print("[Worker] Runtime secrets skipped: no ingest credential", flush=True)
        return False

    base_url = ""
    try:
        with open(SYNC_CONFIG_FILE, encoding="utf-8-sig") as stream:
            cfg = json.load(stream)
        ingest_url = str(cfg.get("msgflowweb_ingest_url") or "").strip()
        if "/api/" in ingest_url:
            base_url = ingest_url.split("/api/", 1)[0].rstrip("/")
    except (OSError, ValueError, TypeError):
        base_url = ""

    if not base_url:
        print("[Worker] Runtime secrets skipped: ingest base URL missing", flush=True)
        return False

    try:
        response = requests.get(
            f"{base_url}/api/internal/settings/runtime-secrets",
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        if response.status_code != 200:
            print(f"[Worker] Runtime secrets fetch failed: HTTP {response.status_code}", flush=True)
            return False
        payload = response.json()
    except Exception as e:
        print(f"[Worker] Runtime secrets fetch failed: {e}", flush=True)
        return False

    api_key = str(payload.get("minimax_api_key") or "").strip()
    endpoint = str(payload.get("minimax_ocr_endpoint") or "").strip()
    if not api_key and not endpoint:
        print("[Worker] Runtime secrets empty; keeping the previous file", flush=True)
        return False

    target = STATE_DIR / "runtime_secrets.json"
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({
        "minimax_api_key": api_key,
        "minimax_ocr_endpoint": endpoint,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    print(f"[Worker] Runtime secrets updated (key={'yes' if api_key else 'env'}, "
          f"endpoint={'set' if endpoint else 'env'})", flush=True)
    return True


def _msgflowweb_base_url(cfg):
    """从本地配置里的 ingest 地址推出 Web 站点根地址。"""
    ingest_url = str(cfg.get("msgflowweb_ingest_url") or "").strip()
    if "/api/" in ingest_url:
        return ingest_url.split("/api/", 1)[0].rstrip("/")
    parsed = urlparse(ingest_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return ""


def reconcile_ocr_orphans():
    """OCR 孤儿对账:把「DB 标着 pending、但本地队列里没有」的图补回队列。

    OCR 的待办存在两本账上 —— Web 库里的 MessageImage.ocrStatus='pending'
    和采集端本地的 ocr_retry_outbox_<channel>.json。消费者只认本地那本,
    所以图一旦从本地队列里掉出去(Web 回写失败、进程被杀、僵尸丢弃),
    就会永远停在 pending:图上的文字再也不会出来。

    这个对账函数一直都有,但从来没有被调度过 —— 2026-11-27 审计:
    库里积压 5.8 万条 pending,而本地队列几乎是空的。
    """
    from ocr_orphan_reconcile import reconcile_ocr_orphans as _reconcile

    try:
        _reconcile(SYNC_CONFIG_FILE, _msgflowweb_base_url)
    except Exception as e:
        print(f"[Worker] OCR orphan reconcile failed: {e}", flush=True)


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
        if not isinstance(tasks, list):
            print("[Worker] Channel sync response has no tasks list")
            return False

        # 权威任务列表写在 cfg["tasks"]。此前这个函数写的是 cfg["channels"] ——
        # 那是个没人读的死键，等于同步一直没生效。
        with config_file_lock(SYNC_CONFIG_FILE):
            with open(SYNC_CONFIG_FILE, encoding="utf-8-sig") as stream:
                config = json.load(stream)
            merge_admin_tasks(config, tasks)
            write_config_atomic(SYNC_CONFIG_FILE, config)

        print(f"[Worker] Synced {len(tasks)} channels from API")
        return True
    except Exception as e:
        print(f"[Worker] Channel sync error: {e}", flush=True)
        return False


def read_lane_task_counts():
    """当前各档位各有多少个启用中的 task。"""
    try:
        with open(SYNC_CONFIG_FILE, encoding="utf-8-sig") as stream:
            config = json.load(stream)
        return count_tasks_by_tier(config.get("tasks", []))
    except (OSError, ValueError, TypeError):
        return {}


def report_runtime_stats(lane, wall_ms, tasks):
    """把这一档实测一轮耗时回传给 Web，页面上就能看到真实的延迟下限。

    间隔调得再小也超不过一轮的墙钟时间 —— 让这个数摆出来，
    比让人凭感觉调要靠谱。
    """
    token = get_ingest_token()
    if not token:
        return False
    try:
        response = requests.post(
            RUNTIME_STATS_API,
            headers={"Authorization": f"Bearer {token}"},
            json={"lane": lane, "wallMs": int(wall_ms), "tasks": int(tasks)},
            timeout=10,
        )
        return response.status_code == 200
    except Exception as e:
        print(f"[Worker][{lane}] Failed to report runtime stats: {e}", flush=True)
        return False


def _kill_process_tree(proc):
    """连同子进程一起杀掉。

    msgflowtrading.py 会再 spawn 每个 task 的 worker，worker 再 spawn lark-cli。
    只 kill 父进程的话，这些孙进程会变成孤儿，继续写 cursor —— 部署文档里
    一直在处理的 zombie 就是这一类。
    """
    try:
        if IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=30,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_lane_batch(lane, interval=None):
    """跑一个档位的批次：spawn msgflowtrading.py <interval> --lane <lane>。

    返回 {"ok": bool, "wall_ms": int, "tasks": int}
    """
    started = time.time()
    cmd = [sys.executable, str(MSGFLOW_SCRIPT)]
    if interval:
        cmd.append(str(int(interval)))
    cmd += ["--lane", lane]
    creation_flags = 0
    if IS_WINDOWS:
        creation_flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        creation_flags = 0

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(BASE_DIR),
            creationflags=creation_flags,
            start_new_session=not IS_WINDOWS,
        )
    except Exception as e:
        print(f"[Worker][{lane}] Failed to start batch: {e}", flush=True)
        return {"ok": False, "wall_ms": int((time.time() - started) * 1000), "tasks": 0}

    timed_out = False
    try:
        stdout, _ = proc.communicate(timeout=BATCH_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        timed_out = True
        print(f"[Worker][{lane}] Batch timeout after {BATCH_TIMEOUT_SEC}s; killing process tree", flush=True)
        _kill_process_tree(proc)
        try:
            stdout, _ = proc.communicate(timeout=30)
        except Exception:
            stdout = b""
    except Exception as e:
        print(f"[Worker][{lane}] Batch failed: {e}", flush=True)
        return {"ok": False, "wall_ms": int((time.time() - started) * 1000), "tasks": 0}

    if stdout:
        print(stdout.decode("utf-8", errors="replace"), flush=True)
    wall_ms = int((time.time() - started) * 1000)
    ok = (not timed_out) and proc.returncode == 0
    print(f"[Worker][{lane}] Batch finished with exit code {proc.returncode} in {wall_ms}ms", flush=True)
    return {"ok": ok, "wall_ms": wall_ms, "tasks": 0}


def lane_loop(lane, state):
    """一条档位通道的主循环。

    state 是这条通道私有的：{"interval": 秒, "last_run": 时间戳}
    """
    # 三条通道错开启动，避免 worker 重启时三批同时开跑造成瞬时并发尖峰。
    time.sleep(state.get("start_delay", 0))

    while True:
        now = time.time()
        interval = state["interval"]

        if now - state["last_run"] >= interval:
            counts = read_lane_task_counts()
            lane_count = counts.get(lane, 0) if counts else None
            if lane_count == 0:
                # 这一档还没有频道 —— 不要空转，每分钟再看一次。
                state["last_run"] = now
                state["last_count_check"] = now
                time.sleep(min(interval, 60))
                continue
            print(f"[Worker][{lane}] Running batch (interval: {interval}s, tasks: {lane_count})", flush=True)
            result = run_lane_batch(lane, interval)
            state["last_run"] = now
            # 把实测耗时回传，页面据此显示这一档真实的延迟下限
            report_runtime_stats(lane, result["wall_ms"], lane_count)

        time.sleep(1)


def main():
    print("[Worker] ========================================", flush=True)
    print("[Worker] Starting tiered dynamic interval worker", flush=True)
    print(f"[Worker] Python: {sys.version}", flush=True)
    print(f"[Worker] Working dir: {os.getcwd()}", flush=True)
    print(f"[Worker] Settings API: {SETTINGS_API}", flush=True)
    print(f"[Worker] Lanes: {', '.join(POLL_TIERS)}", flush=True)
    print("[Worker] ========================================", flush=True)
    sys.stdout.flush()

    print("[Worker] Step 1: Getting scheduling intervals...", flush=True)
    intervals, settings_etag = get_scheduling_settings()
    print("[Worker] Step 2: Starting lane loops...", flush=True)
    sys.stdout.flush()

    # 三条通道各一个线程。共享的只有「间隔」这份配置，
    # 每条通道的批处理都是独立进程，互不占用对方的并行槽位。
    states = {tier: {"interval": intervals.get(tier, DEFAULT_POLL_TIER_INTERVALS[tier]),
                      "last_run": 0.0,
                      "start_delay": index * 3}
              for index, tier in enumerate(POLL_TIERS)}

    threads = []
    for tier in POLL_TIERS:
        thread = threading.Thread(target=lane_loop, args=(tier, states[tier]), daemon=True,
                                  name=f"lane-{tier}")
        thread.start()
        threads.append(thread)

    # 主线程负责刷新间隔配置：日常一天一次，另外接受 SIGHUP 立即重读。
    def _handle_sighup(signum, frame):
        print("[Worker] SIGHUP received; reloading scheduling settings now", flush=True)
        reload_event.set()

    if hasattr(signal, "SIGHUP") and not IS_WINDOWS:
        try:
            signal.signal(signal.SIGHUP, _handle_sighup)
            print("[Worker] Send SIGHUP to apply interval changes immediately", flush=True)
        except (ValueError, OSError):
            pass

    # OCR 孤儿对账的节奏。它跟调度配置无关 —— 配置一天读一次就够,
    # 但孤儿图每时每刻都在产生(回写失败、进程被杀),所以单独按小时跑。
    reconcile_interval = int(os.environ.get("OCR_ORPHAN_RECONCILE_INTERVAL_SEC", "3600"))
    # 刚启动时先等一会儿:服务刚起来,本地队列和 Web 侧都还没稳,
    # 立刻对账容易把正在处理中的图重复拉一遍。
    reconcile_start_delay = int(os.environ.get("OCR_ORPHAN_RECONCILE_START_DELAY_SEC", "120"))
    next_settings_refresh = time.time() + CONFIG_CHECK_INTERVAL
    next_reconcile = time.time() + reconcile_start_delay
    # 运行时密钥一分钟拉一次 —— 管理员在后台换 key 后，采集端很快就能用上。
    secrets_interval = int(os.environ.get("RUNTIME_SECRETS_INTERVAL_SEC", "60"))
    next_secrets_fetch = time.time() + 20

    while True:
        now = time.time()
        timeout = max(1.0, min(next_settings_refresh, next_reconcile, next_secrets_fetch) - now)
        reload_event.wait(timeout=timeout)
        triggered = reload_event.is_set()
        if triggered:
            reload_event.clear()

        now = time.time()
        if now >= next_secrets_fetch:
            next_secrets_fetch = time.time() + secrets_interval
            fetch_runtime_secrets()

        if triggered or now >= next_settings_refresh:
            next_settings_refresh = time.time() + CONFIG_CHECK_INTERVAL
            new_intervals, settings_etag = get_scheduling_settings(intervals, settings_etag)
            for tier in POLL_TIERS:
                new_value = new_intervals.get(tier)
                if new_value and new_value != states[tier]["interval"]:
                    print(f"[Worker] Interval changed [{tier}]: {states[tier]['interval']}s -> {new_value}s", flush=True)
                    states[tier]["interval"] = new_value
            intervals = new_intervals

            # 顺带把频道列表也拉一次。
            #
            # 档位（poll_tier）来自 Web Admin 的频道配置，写在 sync_config.json 里。
            # 管理员改档位时 webhook 会推一次，但那是「尽力而为」—— 漏了一次，
            # 或者像刚部署时那样服务器上的 task 还没有 poll_tier 字段，档位就会失效。
            # 这里每天兜一次底。
            #
            # merge_admin_tasks 在收到不合法的任务列表时会抛错、且写入前校验，
            # 所以拉取失败不会破坏本地配置。
            try:
                sync_channels()
            except Exception as e:
                print(f"[Worker] Daily channel refresh failed: {e}", flush=True)

        if now >= next_reconcile:
            next_reconcile = time.time() + reconcile_interval
            print("[Worker] Reconciling orphaned OCR images...", flush=True)
            reconcile_ocr_orphans()


if __name__ == "__main__":
    main()
