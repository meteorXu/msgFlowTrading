#!/usr/bin/env python3
"""完整验证三个关键问题."""
import os
import paramiko
import sys

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("="*70)
print("问题1: 服务器运行trading后是否有OCR成功？")
print("="*70)

# 用Python直接查询数据库
check_ocr = """
import sys
sys.path.insert(0, '/app/msgflowtrading')
from ingest_client import get_database_url

import psycopg2
conn = psycopg2.connect(get_database_url())
cur = conn.cursor()

# 24小时内OCR统计
cur.execute('''
    SELECT
        COUNT(*) FILTER (WHERE "ocrStatus"='success') as success,
        COUNT(*) FILTER (WHERE "ocrStatus"='pending') as pending,
        COUNT(*) FILTER (WHERE "ocrStatus"='failed') as failed,
        MAX("createdAt") FILTER (WHERE "ocrStatus"='success') as last_success
    FROM "MessageImage"
    WHERE "createdAt" >= NOW() - INTERVAL '24 hours'
''')
row = cur.fetchone()
print(f"24小时内OCR: 成功={row[0]}, 待处理={row[1]}, 失败={row[2]}")
print(f"最近成功时间: {row[3]}")

# 最近5条成功记录
cur.execute('''
    SELECT "createdAt", "imageKey", LENGTH("ocrText") as text_len
    FROM "MessageImage"
    WHERE "ocrStatus"='success'
    ORDER BY "createdAt" DESC LIMIT 5
''')
print("\\n最近5条成功OCR:")
for row in cur.fetchall():
    print(f"  {row[0]} | {row[1][:25]}... | 文本长度:{row[2]}")

conn.close()
"""

stdin, stdout, stderr = ssh.exec_command(f"cd /app/msgflowtrading && python3 << 'EOF'\n{check_ocr}\nEOF")
print(stdout.read().decode('utf-8'))
err = stderr.read().decode('utf-8')
if err:
    print("错误:", err)

print("\n" + "="*70)
print("问题2: push remote后是否能自动重启按新版本跑？")
print("="*70)

# 检查webhook服务
stdin, stdout, stderr = ssh.exec_command("systemctl list-units --all | grep msgflow | grep webhook")
webhook_exists = stdout.read().decode('utf-8').strip()

if webhook_exists:
    stdin, stdout, stderr = ssh.exec_command("systemctl status msgflowtrading-webhook --no-pager | head -10")
    print(stdout.read().decode('utf-8'))
else:
    print("⚠ Webhook服务未部署")
    print("说明: 需要部署webhook服务才能实现push后自动重启")

# 检查最近的代码更新和服务重启
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && git log -1 --oneline")
git_log = stdout.read().decode('utf-8').strip()
print(f"\n服务器当前代码: {git_log}")

stdin, stdout, stderr = ssh.exec_command("systemctl show msgflow-dynamic-worker -p ActiveEnterTimestamp --no-pager")
restart_info = stdout.read().decode('utf-8').strip()
print(f"服务启动时间: {restart_info.split('=')[1]}")

print("\n" + "="*70)
print("问题3: admin/settings配置30秒间隔是否生效？")
print("="*70)

# 读取当前配置
check_interval = """
import sys
sys.path.insert(0, '/app/msgflowtrading')
from ingest_client import get_database_url

import psycopg2
conn = psycopg2.connect(get_database_url())
cur = conn.cursor()

cur.execute("SELECT value FROM \\"SystemSettings\\" WHERE key='fetch_interval_seconds'")
result = cur.fetchone()
if result:
    print(f"数据库配置间隔: {result[0]}秒")
else:
    print("数据库配置间隔: 未设置（默认300秒）")

conn.close()
"""

stdin, stdout, stderr = ssh.exec_command(f"cd /app/msgflowtrading && python3 << 'EOF'\n{check_interval}\nEOF")
print(stdout.read().decode('utf-8'))

# 查看worker日志中的间隔信息
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '30 min ago' | grep -E 'Initial|changed|Running fetch' | head -20")
logs = stdout.read().decode('utf-8').strip()
if logs:
    print("\nWorker最近活动:")
    print(logs)
else:
    print("\n⚠ 最近30分钟无worker活动日志")

# 统计最近10分钟的拉取次数
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 min ago' | grep -c 'Running fetch'")
fetch_count = stdout.read().decode('utf-8').strip()
print(f"\n最近10分钟拉取次数: {fetch_count}")

ssh.close()

print("\n" + "="*70)
print("验证总结")
print("="*70)
print("1. 查看上方OCR成功数量和时间")
print("2. Webhook服务状态（需要部署才能自动更新）")
print("3. 配置间隔和实际拉取频率是否匹配")
print("\n建议操作:")
print("- 访问 https://msgflow.vip/admin/settings 将间隔改为30秒")
print("- 等待60秒后查看worker日志验证间隔变化")
print("- journalctl -u msgflow-dynamic-worker -f")
