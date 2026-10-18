#!/usr/bin/env python3
"""重新处理壹霆 10/15 21:36 的带图片消息"""
import paramiko
import sys

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

sftp = ssh.open_sftp()
with sftp.open('/tmp/reprocess_yiting.py', 'w') as f:
    f.write("""import os
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
import psycopg2
import json

conn = psycopg2.connect(os.environ['DATABASE_URL'])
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

print(f'找到 {len(rows)} 条带图片消息:')
for row in rows:
    print(f'  {row[0]} | {row[1][:40]} | {row[3]}')

target = rows[0]
msg_id = target[0]
message_id = target[1]
image_keys = target[2]

print(f'目标消息: {message_id}')
print(f'图片数量: {len(json.loads(image_keys)) if image_keys else 0}')

cursor.execute('DELETE FROM ocr_queue WHERE "messageId" = %s', (message_id,))
deleted = cursor.rowcount
print(f'删除旧 OCR 记录: {deleted} 条')

cursor.execute('''
INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt")
VALUES (%s, 'pending', NOW(), NOW())
ON CONFLICT DO NOTHING
''', (message_id,))
conn.commit()

print('✓ 已重新加入 OCR 队列')
conn.close()
""")
sftp.close()

print("=== 重新处理壹霆消息 ===")
stdin, stdout, stderr = ssh.exec_command('python3 /tmp/reprocess_yiting.py')
output = stdout.read().decode()
err = stderr.read().decode()
print(output)
if err:
    print('错误:', err)
    ssh.close()
    sys.exit(1)

print("\n等待 5 秒让 OCR consumer 处理...")
import time
time.sleep(5)

print("\n=== 检查 OCR 处理结果 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '30 seconds ago' --no-pager | grep -E 'OCR|image|download' | tail -20")
print(stdout.read().decode())

ssh.close()
