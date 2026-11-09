#!/usr/bin/env python3
"""Apply correct DATABASE_URL from msgflowweb.env."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【应用正确的 DATABASE_URL】\n")

# 1. Read full msgflowweb.env
stdin, stdout, stderr = ssh.exec_command("cat /opt/msgflow/msgflowweb.env")
env_content = stdout.read().decode('utf-8')

# 2. Extract DATABASE_URL
db_url_line = None
for line in env_content.split('\n'):
    if line.startswith('DATABASE_URL='):
        db_url_line = line.strip()
        print(f"找到: {db_url_line[:80]}...")
        break

if not db_url_line:
    print("ERROR: DATABASE_URL not found in msgflowweb.env")
    ssh.close()
    exit(1)

# 3. Apply to msgflowtrading
print("\n配置到 msgflowtrading/.env...")
ssh.exec_command(f"echo '{db_url_line}' > /app/msgflowtrading/.env")[1].read()
print("✓ 已配置")

# 4. Restart worker
print("\n重启 worker...")
ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
time.sleep(5)

# 5. Check status
print("\n服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflow-dynamic-worker")
print(f"  {stdout.read().decode('utf-8').strip()}")

# 6. Monitor for OCR activity
print("\n监控 OCR (等待 20 秒)...")
time.sleep(20)
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '25 seconds ago' --no-pager | grep -E 'BATCH_SUMMARY|consumer' | tail -5")
print(stdout.read().decode('utf-8'))

# 7. Cleanup test scripts
print("\n清理测试脚本...")
ssh.exec_command("cd /app/msgflowtrading && rm -f get_correct_db_url.py find_msgflowweb_db.py final_verification.py check_server_status.py diagnose_ocr_consumer.py apply_correct_db_url.py")[1].read()
print("✓ 已清理")

ssh.close()
print("\n✓ 完成")
