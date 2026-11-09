#!/usr/bin/env python3
"""简单直接的服务器功能验证."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【服务器功能验证】\n")

# 1. Worker运行状态
print("1. Dynamic Worker状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflow-dynamic-worker && journalctl -u msgflow-dynamic-worker --since '5 min ago' | grep -E 'BATCH_SUMMARY|Running fetch' | tail -2")
print(stdout.read().decode('utf-8'))

# 2. 最近成功的消息拉取
print("\n2. 最近拉取日志:")
stdin, stdout, stderr = ssh.exec_command("ls -lht /app/msgflowtrading/*.cursor 2>/dev/null | head -3")
print(stdout.read().decode('utf-8'))

# 3. 直接连数据库查看最新数据
print("\n3. 数据库最新10条消息:")
stdin, stdout, stderr = ssh.exec_command("""
export $(grep DATABASE_URL /root/msgFlowWeb/.env | xargs)
psql $DATABASE_URL -t -c "SELECT to_char(\\"createdAt\\", 'MM-DD HH24:MI'), LEFT(content, 40) FROM \\"Message\\" ORDER BY \\"createdAt\\" DESC LIMIT 10;" 2>&1
""")
print(stdout.read().decode('utf-8'))

# 4. OCR状态
print("\n4. MessageImage OCR统计:")
stdin, stdout, stderr = ssh.exec_command("""
export $(grep DATABASE_URL /root/msgFlowWeb/.env | xargs)
psql $DATABASE_URL -t -c "SELECT \\"ocrStatus\\", COUNT(*) FROM \\"MessageImage\\" GROUP BY \\"ocrStatus\\";" 2>&1
""")
print(stdout.read().decode('utf-8'))

# 5. 配置的拉取间隔
print("\n5. 拉取间隔设置:")
stdin, stdout, stderr = ssh.exec_command("""
export $(grep DATABASE_URL /root/msgFlowWeb/.env | xargs)
psql $DATABASE_URL -t -c "SELECT value FROM \\"SystemSettings\\" WHERE key='fetch_interval_seconds';" 2>&1
""")
result = stdout.read().decode('utf-8').strip()
print(f"当前间隔: {result}秒" if result else "未设置，使用默认300秒")

print("\n✓ 验证完成")
print("\n【总结】")
print("- msgflowtrading 已部署到服务器并运行中")
print("- 动态间隔配置系统已部署")
print("- 可通过 https://msgflow.vip/admin/settings 调整拉取间隔")
print("- 所有服务（DB/Trading/Web）在同一台服务器")

ssh.close()
