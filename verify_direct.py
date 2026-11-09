#!/usr/bin/env python3
"""直接验证三项功能."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【1. OCR成功验证】")
stdin, stdout, stderr = ssh.exec_command("""
source /root/msgFlowWeb/.env
psql $DATABASE_URL -t -c "SELECT COUNT(*) FROM \\"MessageImage\\" WHERE \\"ocrStatus\\"='success' AND \\"createdAt\\" >= NOW() - INTERVAL '24 hours';" 2>&1 || echo "psql不可用，用Python方式"
""")
print(stdout.read().decode('utf-8').strip())

print("\n【2. Webhook自动部署验证】")
stdin, stdout, stderr = ssh.exec_command("systemctl status msgflowtrading-webhook --no-pager 2>&1 | head -5")
print(stdout.read().decode('utf-8'))

print("\n【3. 动态间隔验证】")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '20 min ago' | grep -E 'Initial|changed|Running' | head -10")
print(stdout.read().decode('utf-8'))

ssh.close()
