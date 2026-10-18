#!/usr/bin/env python3
"""
同步本地 sync_config.json 到腾讯云服务器
检查并修复 webhook 配置缺失问题
"""
import json
import subprocess
import sys
from pathlib import Path

LOCAL_CONFIG = Path(__file__).parent / "sync_config.json"
SERVER_HOST = "root@msgflow.vip"
SERVER_CONFIG = "/root/msgflowtrading/sync_config.json"

def main():
    # 读取本地配置
    print("Reading local config...")
    with open(LOCAL_CONFIG, encoding="utf-8") as f:
        local_cfg = json.load(f)

    # 下载服务器配置
    print(f"Downloading server config from {SERVER_HOST}...")
    result = subprocess.run(
        ["scp", f"{SERVER_HOST}:{SERVER_CONFIG}", "server_config.json"],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        print(f"Failed to download server config: {result.stderr}")
        return 1

    # 读取服务器配置
    with open("server_config.json", encoding="utf-8") as f:
        server_cfg = json.load(f)

    # 检查差异
    print("\n=== Checking differences ===")

    webhook_issues = []
    for i, task in enumerate(server_cfg.get("tasks", [])):
        local_task = None
        for lt in local_cfg.get("tasks", []):
            if lt.get("group_name") == task.get("group_name"):
                local_task = lt
                break

        if local_task:
            local_webhooks = local_task.get("webhooks", [])
            server_webhooks = task.get("webhooks", [])

            if local_webhooks and not server_webhooks:
                webhook_issues.append({
                    "index": i,
                    "name": task.get("group_name"),
                    "local": local_webhooks,
                    "server": server_webhooks
                })

    if webhook_issues:
        print(f"\nFound {len(webhook_issues)} tasks with missing webhooks on server:")
        for issue in webhook_issues:
            print(f"  - Task {issue['index']}: {issue['name']}")
            print(f"    Local has {len(issue['local'])} webhook(s), server has {len(issue['server'])}")

        print("\n=== Syncing config to server ===")
        answer = input("Upload local config to server? (yes/no): ")
        if answer.lower() == "yes":
            result = subprocess.run(
                ["scp", LOCAL_CONFIG, f"{SERVER_HOST}:{SERVER_CONFIG}"],
                capture_output=True,
                text=True
            )
            if result.returncode == 0:
                print("✓ Config uploaded successfully")
                print("\nRestart the server service to apply changes:")
                print("  ssh root@msgflow.vip 'systemctl restart msgflow-dynamic-worker'")
            else:
                print(f"✗ Upload failed: {result.stderr}")
                return 1
    else:
        print("✓ No webhook issues found")

    return 0

if __name__ == "__main__":
    sys.exit(main())
