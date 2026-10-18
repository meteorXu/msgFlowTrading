#!/usr/bin/env python3
"""
诊断脚本：检查本地和服务器环境差异
"""
import sys
import platform
import subprocess
from pathlib import Path

def check_environment():
    print("=" * 60)
    print("Environment Diagnostics")
    print("=" * 60)

    # 系统信息
    print(f"\n[System]")
    print(f"  Platform: {sys.platform}")
    print(f"  OS: {platform.system()} {platform.release()}")
    print(f"  Python: {sys.version.split()[0]}")
    print(f"  Architecture: {platform.machine()}")

    # 检查关键工具
    print(f"\n[Tools]")
    tools = ["lark-cli", "python3", "git", "curl"]
    for tool in tools:
        try:
            if sys.platform == "win32":
                result = subprocess.run(
                    ["where", tool],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
            else:
                result = subprocess.run(
                    ["which", tool],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
            if result.returncode == 0:
                print(f"  ✓ {tool}: {result.stdout.strip().split()[0]}")
            else:
                print(f"  ✗ {tool}: not found")
        except Exception as e:
            print(f"  ✗ {tool}: error - {e}")

    # 检查配置文件
    print(f"\n[Config Files]")
    base_dir = Path(__file__).parent.resolve()
    config_files = [
        "sync_config.json",
        "msgflowtrading.py",
        "ocr_queue_consumer.py",
        "webhook_server.py"
    ]
    for file in config_files:
        path = base_dir / file
        if path.exists():
            print(f"  ✓ {file}: {path}")
        else:
            print(f"  ✗ {file}: not found")

    # 检查环境变量
    print(f"\n[Environment Variables]")
    import os
    env_vars = [
        "MSGFLOW_WORKER_TIMEOUT_SEC",
        "MSGFLOW_MAX_PARALLEL_TASKS",
        "OCR_QUEUE_CONSUMER_COUNT",
        "OCR_QUEUE_CONSUMER_INDEX"
    ]
    for var in env_vars:
        value = os.environ.get(var)
        if value:
            print(f"  ✓ {var}: {value}")
        else:
            print(f"  - {var}: not set")

    # 平台特定检查
    print(f"\n[Platform-Specific]")
    if sys.platform == "win32":
        print("  Windows environment detected")
        print("  - Task scheduler: use PowerShell scripts")
        print("  - Paths: use backslashes")
    else:
        print("  Linux environment detected")
        print("  - Cron: use shell scripts")
        print("  - Paths: use forward slashes")
        # 检查 systemd 服务
        try:
            result = subprocess.run(
                ["systemctl", "list-units", "--type=service", "--all", "|", "grep", "msgflow"],
                shell=True,
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.stdout.strip():
                print(f"  Services:\n{result.stdout}")
        except:
            pass

    print("\n" + "=" * 60)

if __name__ == "__main__":
    check_environment()
