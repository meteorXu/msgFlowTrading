#!/usr/bin/env python3
"""Check OCR logs directly."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【检查 OCR 消费者日志】\n")

# Wait for a batch cycle
print("等待 30 秒批次...")
time.sleep(30)

# Get recent logs
print("\n最近日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '35 seconds ago' --no-pager")
logs = stdout.read().decode('utf-8')
print(logs)

# Check for OCR consumer startup
print("\n\n=== OCR Consumer 启动检查 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep -i 'consumer\\|ocr'")
print(stdout.read().decode('utf-8'))

ssh.close()
