#!/usr/bin/env python3
"""Get and apply DATABASE_URL from msgflowweb.env."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

# Get DATABASE_URL
stdin, stdout, stderr = ssh.exec_command("grep '^DATABASE_URL=' /opt/msgflow/msgflowweb.env")
db_url = stdout.read().decode('utf-8').strip()

if db_url:
    print(f"找到: {db_url[:80]}...")

    # Apply
    ssh.exec_command(f"echo '{db_url}' > /app/msgflowtrading/.env")[1].read()
    ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
    print("\n✓ 已配置并重启")

    time.sleep(15)

    # Check
    stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '20 seconds ago' --no-pager | grep -E 'BATCH_SUMMARY|consumer' | tail -3")
    print("\n最新状态:")
    print(stdout.read().decode('utf-8'))
else:
    print("ERROR: DATABASE_URL not found")

ssh.close()
