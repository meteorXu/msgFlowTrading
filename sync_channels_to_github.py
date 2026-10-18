#!/usr/bin/env python3
"""
实现 Web Admin Channels 自动同步到 GitHub
当 https://msgflow.vip/admin/channels 有任何变更时触发
"""
import json
import subprocess
import sys
from pathlib import Path

def sync_channels_to_github():
    """
    从 Web API 拉取 channels 配置并推送到 GitHub
    步骤：
    1. 从 Web API 获取最新 channels
    2. 更新本地 sync_config.json
    3. git pull (确保本地是最新)
    4. git add + commit
    5. git push
    """
    import requests

    API_BASE = "https://msgflow.vip"
    CHANNELS_API = f"{API_BASE}/api/admin/channels/sync"
    REPO_DIR = Path(__file__).parent.resolve()
    CONFIG_FILE = REPO_DIR / "sync_config.json"

    print("="*80)
    print("🔄 同步 Channels 配置到 GitHub")
    print("="*80)

    # 1. 从 Web API 获取最新配置
    print("\n1️⃣ 从 Web API 获取最新 channels...")
    try:
        response = requests.get(CHANNELS_API, timeout=10)
        if response.status_code != 200:
            print(f"❌ API 请求失败: HTTP {response.status_code}")
            return False

        data = response.json()
        tasks = data.get("tasks", [])
        print(f"✅ 获取到 {len(tasks)} 个 channels")
    except Exception as e:
        print(f"❌ 获取配置失败: {e}")
        return False

    # 2. 更新本地 sync_config.json
    print("\n2️⃣ 更新本地 sync_config.json...")
    try:
        # 读取现有配置（保留其他字段）
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, 'r', encoding='utf-8-sig') as f:
                config = json.load(f)
        else:
            config = {}

        # 更新 tasks
        config["tasks"] = tasks
        config["msgflowweb_ingest_url"] = data.get("msgflowweb_ingest_url", config.get("msgflowweb_ingest_url"))
        config["msgflowweb_ingest_token"] = data.get("msgflowweb_ingest_token", config.get("msgflowweb_ingest_token"))

        # 写入文件
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)

        print(f"✅ 已更新 sync_config.json")
    except Exception as e:
        print(f"❌ 更新配置文件失败: {e}")
        return False

    # 3. Git pull（确保本地是最新）
    print("\n3️⃣ Git pull（先拉取远程最新）...")
    try:
        result = subprocess.run(
            ["git", "pull", "origin", "master"],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            timeout=30
        )
        if result.returncode != 0:
            print(f"⚠️ Git pull 失败: {result.stderr}")
            print("尝试继续...")
        else:
            print(f"✅ Git pull 成功")
    except Exception as e:
        print(f"⚠️ Git pull 异常: {e}")

    # 4. 检查是否有变更
    print("\n4️⃣ 检查是否有变更...")
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "sync_config.json"],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True
        )
        if not result.stdout.strip():
            print("ℹ️ sync_config.json 无变更，跳过提交")
            return True

        print(f"✅ 检测到变更:\n{result.stdout}")
    except Exception as e:
        print(f"❌ 检查变更失败: {e}")
        return False

    # 5. Git add + commit
    print("\n5️⃣ Git add + commit...")
    try:
        # Add
        subprocess.run(
            ["git", "add", "sync_config.json"],
            cwd=str(REPO_DIR),
            check=True
        )

        # Commit
        commit_msg = f"chore: sync channels from Web Admin\n\n- Updated {len(tasks)} channels\n- Auto-synced from {CHANNELS_API}"
        subprocess.run(
            ["git", "commit", "-m", commit_msg],
            cwd=str(REPO_DIR),
            check=True,
            capture_output=True,
            text=True
        )
        print("✅ Git commit 成功")
    except subprocess.CalledProcessError as e:
        print(f"❌ Git commit 失败: {e}")
        return False

    # 6. Git push
    print("\n6️⃣ Git push...")
    try:
        result = subprocess.run(
            ["git", "push", "origin", "master"],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            timeout=30
        )
        if result.returncode != 0:
            print(f"❌ Git push 失败: {result.stderr}")
            return False

        print("✅ Git push 成功")
        print("\n" + "="*80)
        print("🎉 Channels 配置已同步到 GitHub")
        print("="*80)
        return True
    except Exception as e:
        print(f"❌ Git push 异常: {e}")
        return False

if __name__ == "__main__":
    success = sync_channels_to_github()
    sys.exit(0 if success else 1)
