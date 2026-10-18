#!/usr/bin/env python3
"""
从 msgFlowWeb 同步频道配置到本地 sync_config.json
用于服务器定时拉取最新的频道配置

支持 Linux 和 Windows 平台
"""
import json
import sys
import requests
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"
WEB_SYNC_URL = "https://www.msgflow.vip/api/admin/channels/sync"

IS_LINUX = sys.platform.startswith("linux")

def main():
    print("[sync] Fetching channel config from web...")

    try:
        resp = requests.get(WEB_SYNC_URL, timeout=10)
        resp.raise_for_status()
        web_data = resp.json()
        web_tasks = web_data.get("tasks", [])

        print(f"[sync] Received {len(web_tasks)} tasks from web")

        # 读取本地配置
        with open(CONFIG_FILE, encoding="utf-8") as f:
            local_cfg = json.load(f)

        # 保留本地的全局配置
        merged_cfg = {
            "global_filters": local_cfg.get("global_filters", {}),
            "notify_user_id": local_cfg.get("notify_user_id", ""),
            "msgflowweb_ingest_url": local_cfg.get("msgflowweb_ingest_url", ""),
            "msgflowweb_ingest_token": local_cfg.get("msgflowweb_ingest_token", ""),
            "msgflowweb_ingest_batch_size": local_cfg.get("msgflowweb_ingest_batch_size", 20),
            "ocr_queue_consumer_count": local_cfg.get("ocr_queue_consumer_count", 3),
            "max_parallel_tasks": local_cfg.get("max_parallel_tasks", 4),
            "stock_temperature": local_cfg.get("stock_temperature", {}),
            "tasks": web_tasks
        }

        # 写入本地配置
        tmp_file = CONFIG_FILE.with_suffix(".tmp")
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(merged_cfg, f, ensure_ascii=False, indent=2)

        tmp_file.replace(CONFIG_FILE)

        print(f"[sync] ✓ Updated {CONFIG_FILE}")
        return 0

    except Exception as e:
        print(f"[sync] ✗ Failed: {e}")
        return 1

if __name__ == "__main__":
    sys.exit(main())
