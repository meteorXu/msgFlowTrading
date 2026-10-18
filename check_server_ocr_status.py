#!/usr/bin/env python3
"""检查服务器上的 OCR 状态和数据库"""
import paramiko

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = "Xulx1108"

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

# 上传查询脚本
script_content = """#!/usr/bin/env python3
import sys
import os
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
sys.path.insert(0, '/root/msgflowtrading')

# 直接使用 psycopg2
import psycopg2
conn = psycopg2.connect(os.environ['DATABASE_URL'])
cursor = conn.cursor()

print('=== 最近24小时消息统计 ===')
cursor.execute('SELECT COUNT(*) FROM messages WHERE "createdAt" > NOW() - INTERVAL \\'24 hours\\'')
print(f'总消息数: {cursor.fetchone()[0]}')

cursor.execute('SELECT COUNT(*) FROM messages WHERE "createdAt" > NOW() - INTERVAL \\'24 hours\\' AND "imageKeys" IS NOT NULL AND "imageKeys" != \\'[]\\' AND "imageKeys" != \\'{}\\'')
print(f'带图片消息: {cursor.fetchone()[0]}')

print('\\n=== OCR队列状态 ===')
cursor.execute('SELECT status, COUNT(*) FROM ocr_queue GROUP BY status')
rows = cursor.fetchall()
if rows:
    for row in rows:
        print(f'{row[0]}: {row[1]}')
else:
    print('OCR队列为空')

print('\\n=== 最近5条OCR记录 ===')
cursor.execute('SELECT "messageId", status, "createdAt" FROM ocr_queue ORDER BY "createdAt" DESC LIMIT 5')
rows = cursor.fetchall()
if rows:
    for row in rows:
        print(f'{row[0][:40]} | {row[1]} | {row[2]}')
else:
    print('无OCR记录')

print('\\n=== 最近成功的OCR ===')
cursor.execute('SELECT "messageId", status, "createdAt" FROM ocr_queue WHERE status=\\'completed\\' ORDER BY "createdAt" DESC LIMIT 3')
rows = cursor.fetchall()
if rows:
    for row in rows:
        print(f'{row[0][:40]} | {row[2]}')
else:
    print('无成功OCR记录')

conn.close()
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/check_ocr.py', 'w') as f:
    f.write(script_content)
sftp.close()

print("执行数据库查询...")
stdin, stdout, stderr = ssh.exec_command('python3 /tmp/check_ocr.py')
print(stdout.read().decode())
err = stderr.read().decode()
if err:
    print('错误:', err)

print("\n=== 最近OCR日志 (最近5分钟) ===")
stdin, stdout, stderr = ssh.exec_command('journalctl -u msgflow-dynamic-worker --since "5 minutes ago" --no-pager | grep -E "OCR|draining|exception|Batch done" | tail -15')
print(stdout.read().decode())

ssh.close()
