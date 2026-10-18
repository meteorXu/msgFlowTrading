#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

# 上传并执行 Python 脚本
script = """
import sys
import os
sys.path.insert(0, '/root/msgflowtrading')
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'

from msgflowtrading import get_db
import json

conn = get_db()
cursor = conn.cursor()

cursor.execute("SELECT id FROM channels WHERE name='壹霆'")
row = cursor.fetchone()
if not row:
    print('ERROR: 壹霆频道未找到')
    exit(1)
channel_id = row[0]
print(f'壹霆频道 ID: {channel_id}')

cursor.execute('''
SELECT id, "messageId", "imageKeys", "createdAt"
FROM messages
WHERE "channelId" = %s
AND "createdAt" >= '2026-10-15 21:00:00'
AND "createdAt" <= '2026-10-15 22:00:00'
AND "imageKeys" IS NOT NULL
AND "imageKeys" != '[]'
AND "imageKeys" != '{}'
ORDER BY "createdAt"
''', (channel_id,))

rows = cursor.fetchall()
if not rows:
    print('ERROR: 未找到符合条件的消息')
    exit(1)

print(f'找到 {len(rows)} 条带图片消息')
for row in rows:
    print(f'  {row[1][:40]} | {row[3]}')

target = rows[0]
message_id = target[1]
image_keys = target[2]

print(f'\\n目标消息: {message_id}')
print(f'图片: {image_keys}')

cursor.execute('DELETE FROM ocr_queue WHERE "messageId" = %s', (message_id,))
print(f'删除旧 OCR 记录: {cursor.rowcount} 条')

cursor.execute('''
INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt")
VALUES (%s, 'pending', NOW(), NOW())
''', (message_id,))
conn.commit()

print('✓ 已加入 OCR 队列')
conn.close()
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/reprocess.py', 'w') as f:
    f.write(script)
sftp.close()

print("=== 查找并重新处理壹霆消息 ===")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/reprocess.py')
print(stdout.read().decode())
err = stderr.read().decode()
if err:
    print('错误:', err)

print("\n等待 10 秒让 OCR consumer 处理...")
time.sleep(10)

print("\n=== 查看 OCR 日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '20 seconds ago' --no-pager | grep -iE 'OCR|downloading|image|completed|failed' | tail -40")
print(stdout.read().decode())

ssh.close()
