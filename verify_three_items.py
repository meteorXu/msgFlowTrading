#!/usr/bin/env python3
"""验证服务器上的三个关键功能."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("=" * 60)
print("【1. 验证服务器OCR是否成功】")
print("=" * 60)

# 查看最近的OCR成功记录
stdin, stdout, stderr = ssh.exec_command("""
cd /app/msgflowtrading
python3 << 'EOF'
import os
with open('/root/msgFlowWeb/.env') as f:
    for line in f:
        if line.startswith('DATABASE_URL='):
            os.environ['DATABASE_URL'] = line.strip().split('=', 1)[1].strip('"')
            break

import psycopg2
conn = psycopg2.connect(os.environ['DATABASE_URL'])
cur = conn.cursor()

# 最近成功的OCR
cur.execute('''
    SELECT "imageKey", "ocrText", "createdAt"
    FROM "MessageImage"
    WHERE "ocrStatus"='success'
    ORDER BY "createdAt" DESC
    LIMIT 5
''')
print("最近5条OCR成功记录:")
for row in cur.fetchall():
    print(f"  {row[2]} | {row[0][:30]} | OCR长度:{len(row[1] or '')}")

# 统计
cur.execute('''
    SELECT
        COUNT(*) FILTER (WHERE "ocrStatus"='success') as success,
        COUNT(*) FILTER (WHERE "ocrStatus"='pending') as pending,
        COUNT(*) FILTER (WHERE "ocrStatus"='failed') as failed
    FROM "MessageImage"
    WHERE "createdAt" >= NOW() - INTERVAL '24 hours'
''')
row = cur.fetchone()
print(f"\n24小时内OCR统计:")
print(f"  成功: {row[0]}")
print(f"  待处理: {row[1]}")
print(f"  失败: {row[2]}")

conn.close()
EOF
""")
print(stdout.read().decode('utf-8'))

print("\n" + "=" * 60)
print("【2. 验证Git Push后重启情况】")
print("=" * 60)

# 检查webhook服务
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflowtrading-webhook")
webhook_status = stdout.read().decode('utf-8').strip()
print(f"Webhook服务状态: {webhook_status}")

# 查看最近的webhook触发
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflowtrading-webhook --since '1 hour ago' | grep -E 'Deployment|push|restart' | tail -5")
webhook_logs = stdout.read().decode('utf-8').strip()
if webhook_logs:
    print("最近webhook活动:")
    print(webhook_logs)
else:
    print("最近1小时无webhook触发记录")

# 检查worker最后重启时间
stdin, stdout, stderr = ssh.exec_command("systemctl show msgflow-dynamic-worker -p ActiveEnterTimestamp")
restart_time = stdout.read().decode('utf-8').strip()
print(f"\n{restart_time}")

print("\n" + "=" * 60)
print("【3. 测试动态间隔配置】")
print("=" * 60)

# 读取当前配置
stdin, stdout, stderr = ssh.exec_command("""
cd /app/msgflowtrading
python3 << 'EOF'
import os
with open('/root/msgFlowWeb/.env') as f:
    for line in f:
        if line.startswith('DATABASE_URL='):
            os.environ['DATABASE_URL'] = line.strip().split('=', 1)[1].strip('"')
            break

import psycopg2
conn = psycopg2.connect(os.environ['DATABASE_URL'])
cur = conn.cursor()

cur.execute("SELECT value FROM \\"SystemSettings\\" WHERE key='fetch_interval_seconds'")
result = cur.fetchone()
if result:
    print(f"当前配置间隔: {result[0]}秒")
else:
    print("当前配置间隔: 未设置（默认300秒）")

conn.close()
EOF
""")
print(stdout.read().decode('utf-8'))

# 查看worker是否读取配置
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 min ago' | grep -E 'interval|Interval' | tail -3")
interval_logs = stdout.read().decode('utf-8').strip()
if interval_logs:
    print("\nWorker间隔日志:")
    print(interval_logs)

# 查看最近的拉取频率
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 min ago' | grep 'Running fetch' | tail -5")
fetch_logs = stdout.read().decode('utf-8').strip()
if fetch_logs:
    print("\n最近5次拉取时间:")
    print(fetch_logs)

ssh.close()

print("\n" + "=" * 60)
print("【验证总结】")
print("=" * 60)
print("请根据上述输出检查:")
print("1. OCR成功记录数量和最近时间")
print("2. Webhook服务状态和最近触发记录")
print("3. 当前间隔配置和实际拉取频率")
print("\n建议: 访问 https://msgflow.vip/admin/settings")
print("      将间隔改为30秒，保存后观察日志变化")
