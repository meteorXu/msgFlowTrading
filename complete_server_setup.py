#!/usr/bin/env python3
"""
完整的服务器设置脚本：
1. 上传 sync_channels_from_web.py 到服务器
2. 设置 crontab
3. 测试同步
4. 验证配置
"""
import os
import paramiko
import sys
from pathlib import Path

SERVER_HOST = "msgflow.vip"
SERVER_USER = "root"
SERVER_PASS = os.environ['MSG_SSH_PASSWORD']
SERVER_TRADING_PATH = "/app/msgflowtrading"

def connect_ssh():
    print(f"[SSH] Connecting to {SERVER_USER}@{SERVER_HOST}...")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(hostname=SERVER_HOST, username=SERVER_USER, password=SERVER_PASS, timeout=10)
        print("[SSH] ✓ Connected")
        return client
    except Exception as e:
        print(f"[SSH] ✗ Failed: {e}")
        return None

def upload_file(client, local_path, remote_path):
    """上传文件到服务器"""
    print(f"\n[UPLOAD] {local_path} → {remote_path}")
    try:
        sftp = client.open_sftp()
        sftp.put(str(local_path), remote_path)
        sftp.chmod(remote_path, 0o755)  # 设置可执行权限
        sftp.close()
        print("[UPLOAD] ✓ Success")
        return True
    except Exception as e:
        print(f"[UPLOAD] ✗ Failed: {e}")
        return False

def exec_cmd(client, cmd, desc=""):
    if desc:
        print(f"\n[{desc}]")
    print(f"$ {cmd}")
    stdin, stdout, stderr = client.exec_command(cmd)
    exit_code = stdout.channel.recv_exit_status()
    output = stdout.read().decode('utf-8', errors='replace')
    error = stderr.read().decode('utf-8', errors='replace')
    if output:
        print(output.rstrip())
    if error and exit_code != 0:
        print(f"ERROR: {error.rstrip()}")
    return exit_code, output, error

def main():
    client = connect_ssh()
    if not client:
        return 1

    try:
        base_dir = Path(__file__).parent.resolve()

        # 1. 上传 sync_channels_from_web.py
        local_sync_script = base_dir / "sync_channels_from_web.py"
        if not local_sync_script.exists():
            print(f"[ERROR] Local file not found: {local_sync_script}")
            return 1

        if not upload_file(client, local_sync_script, f"{SERVER_TRADING_PATH}/sync_channels_from_web.py"):
            return 1

        # 2. 测试同步脚本
        exec_cmd(client,
                f"cd {SERVER_TRADING_PATH} && /usr/bin/python3 sync_channels_from_web.py",
                "测试同步脚本")

        # 3. 查看同步后的配置
        exec_cmd(client,
                f"cat {SERVER_TRADING_PATH}/sync_config.json | python3 -m json.tool | head -30",
                "查看配置文件前30行")

        # 4. 设置 crontab
        print("\n[设置 Crontab]")
        code, current_cron, _ = client.exec_command("crontab -l 2>/dev/null")
        current_cron = current_cron.read().decode('utf-8', errors='replace')

        cron_entry = f"0 * * * * cd {SERVER_TRADING_PATH} && /usr/bin/python3 sync_channels_from_web.py >> /var/log/msgflow-sync.log 2>&1"

        if "sync_channels_from_web.py" in current_cron:
            print("Crontab 任务已存在")
        else:
            new_cron = current_cron.rstrip() + f"\n{cron_entry}\n"
            stdin, stdout, stderr = client.exec_command("crontab -")
            stdin.write(new_cron)
            stdin.channel.shutdown_write()
            exit_code = stdout.channel.recv_exit_status()
            if exit_code == 0:
                print("✓ Crontab 任务已添加")
            else:
                print(f"✗ 添加失败: {stderr.read().decode()}")

        # 5. 验证 crontab
        exec_cmd(client, "crontab -l | grep -E '(msgflow|sync)'", "验证 Crontab")

        # 6. 查看任务统计
        exec_cmd(client,
                f"python3 -c \"import json; cfg=json.load(open('{SERVER_TRADING_PATH}/sync_config.json')); print(f'Total tasks: {{len(cfg.get(\\\"tasks\\\", []))}}'); print(f'Ingest URL: {{cfg.get(\\\"msgflowweb_ingest_url\\\", \\\"N/A\\\")}}')\"",
                "统计任务数量")

        # 7. 检查最近的 ingest 活动
        exec_cmd(client,
                "journalctl -u msgflow-dynamic-worker --since '1 hour ago' | grep -E '(ingested=|ingest_skipped=)' | tail -10",
                "查看最近 1 小时的 ingest 活动")

        print("\n" + "="*60)
        print("✓ 服务器配置完成")
        print("="*60)
        print("\n下一步:")
        print("1. 等待下一个小时的 crontab 自动同步")
        print("2. 或手动触发: ssh root@msgflow.vip 'cd /app/msgflowtrading && python3 sync_channels_from_web.py'")
        print("3. 查看同步日志: ssh root@msgflow.vip 'tail -f /var/log/msgflow-sync.log'")

        return 0

    finally:
        client.close()
        print("\n[SSH] Connection closed")

if __name__ == "__main__":
    sys.exit(main())
