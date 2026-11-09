#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("=== 检查 OCR Consumer 启动 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep -i 'starting\\|consumer\\|database'")
print(stdout.read().decode('utf-8'))

print("\n=== 最近 5 个批次摘要 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep BATCH_SUMMARY | tail -5")
print(stdout.read().decode('utf-8'))

print("\n=== OCR 相关日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep -i ocr")
print(stdout.read().decode('utf-8'))

ssh.close()
