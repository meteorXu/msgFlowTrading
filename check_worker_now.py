#!/usr/bin/env python3
"""Check worker status and logs immediately."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("=== Worker 状态 ===")
stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager -n 0")
print(stdout.read().decode('utf-8'))

print("\n=== 最近50行日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 50 --no-pager")
print(stdout.read().decode('utf-8'))

print("\n=== DATABASE_URL 配置 ===")
stdin, stdout, stderr = ssh.exec_command("cat /app/msgflowtrading/.env")
print(stdout.read().decode('utf-8'))

print("\n=== Worker 进程 ===")
stdin, stdout, stderr = ssh.exec_command("ps aux | grep msgflow_dynamic_worker | grep -v grep")
print(stdout.read().decode('utf-8'))

ssh.close()
