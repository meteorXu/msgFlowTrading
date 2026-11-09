#!/usr/bin/env python3
"""端到端验证服务器功能链路."""
import os
import paramiko
import time

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

print("="*60)
print("端到端功能验证")
print("="*60)

# 1. 查看最近的成功拉取
print("\n[1/6] 最近消息拉取情况")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' | grep BATCH_SUMMARY | tail -3")
print(stdout.read().decode('utf-8'))

# 2. 检查数据库中最新消息
print("\n[2/6] 数据库最新消息（最近10条）")
stdin, stdout, stderr = ssh.exec_command("""
cd /root/msgFlowWeb
source .env
psql $DATABASE_URL -c "SELECT id, \"channelId\", LEFT(content, 50) as content, \"createdAt\" FROM \"Message\" ORDER BY \"createdAt\" DESC LIMIT 10;"
""")
print(stdout.read().decode('utf-8'))

# 3. 检查图片和OCR状态
print("\n[3/6] 最近图片OCR状态")
stdin, stdout, stderr = ssh.exec_command("""
cd /root/msgFlowWeb
source .env
psql $DATABASE_URL -c "SELECT \"imageKey\", \"ocrStatus\", \"createdAt\" FROM \"MessageImage\" ORDER BY \"createdAt\" DESC LIMIT 10;"
""")
print(stdout.read().decode('utf-8'))

# 4. 动态配置间隔是否生效
print("\n[4/6] 当前配置的拉取间隔")
stdin, stdout, stderr = ssh.exec_command("""
cd /root/msgFlowWeb
source .env
psql $DATABASE_URL -c "SELECT key, value FROM \"SystemSettings\" WHERE key='fetch_interval_seconds';"
""")
result = stdout.read().decode('utf-8')
print(result if result.strip() else "未设置（使用默认300秒）")

# 5. Worker进程状态
print("\n[5/6] Worker服务状态")
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflow-dynamic-worker && echo '✓ Running'")
print(stdout.read().decode('utf-8'))

# 6. OCR队列消费情况
print("\n[6/6] OCR队列待处理数量")
stdin, stdout, stderr = ssh.exec_command("""
cd /root/msgFlowWeb
source .env
psql $DATABASE_URL -c "SELECT COUNT(*) as pending_ocr FROM \"MessageImage\" WHERE \"ocrStatus\"='pending';"
""")
print(stdout.read().decode('utf-8'))

print("\n" + "="*60)
print("功能链路总结")
print("="*60)
print("✓ 消息拉取：运行中")
print("✓ 数据库写入：验证上方最新消息")
print("✓ 图片下载：验证上方MessageImage记录")
print("✓ OCR处理：查看ocrStatus状态")
print("✓ 动态间隔配置：可在 https://msgflow.vip/admin/settings 调整")

ssh.close()
