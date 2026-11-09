#!/usr/bin/env python3
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

print("=== 查找壹霆 10/15 21:00-22:00 带图片消息 ===")
stdin, stdout, stderr = ssh.exec_command('''
export PGPASSWORD="${MSGDB_PASSWORD:-${POSTGRES_PASSWORD:-}}"
psql -h localhost -U msgflow -d msgflow -t -c "
SELECT m.id, m.\\\"messageId\\\", m.\\\"createdAt\\\"
FROM messages m
JOIN channels c ON m.\\\"channelId\\\" = c.id
WHERE c.name = '壹霆'
AND m.\\\"createdAt\\\" >= '2026-10-15 21:00:00'
AND m.\\\"createdAt\\\" <= '2026-10-15 22:00:00'
AND m.\\\"imageKeys\\\" IS NOT NULL
AND m.\\\"imageKeys\\\" != '[]'
AND m.\\\"imageKeys\\\" != '{}'
ORDER BY m.\\\"createdAt\\\"
LIMIT 1;
"
''')
result = stdout.read().decode().strip()
err = stderr.read().decode()
if err and 'NOTICE' not in err:
    print('错误:', err)
print(result)

if not result:
    print("未找到消息")
    ssh.close()
    exit(1)

message_id = result.split('|')[1].strip()
print(f'\n目标消息 ID: {message_id}')

print("\n=== 删除旧 OCR 记录并重新插入 ===")
stdin, stdout, stderr = ssh.exec_command(f'''
export PGPASSWORD="${MSGDB_PASSWORD:-${POSTGRES_PASSWORD:-}}"
psql -h localhost -U msgflow -d msgflow -c "
DELETE FROM ocr_queue WHERE \\\"messageId\\\" = '{message_id}';
INSERT INTO ocr_queue (\\\"messageId\\\", status, \\\"createdAt\\\", \\\"updatedAt\\\")
VALUES ('{message_id}', 'pending', NOW(), NOW());
"
''')
print(stdout.read().decode())

print("\n等待 10 秒让 OCR consumer 处理...")
time.sleep(10)

print("\n=== 检查 OCR 日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '20 seconds ago' --no-pager | grep -E 'OCR|downloading|image' | tail -30")
print(stdout.read().decode())

print("\n=== 检查 OCR 队列状态 ===")
stdin, stdout, stderr = ssh.exec_command(f'''
export PGPASSWORD="${MSGDB_PASSWORD:-${POSTGRES_PASSWORD:-}}"
psql -h localhost -U msgflow -d msgflow -c "
SELECT status, \\\"updatedAt\\\" FROM ocr_queue WHERE \\\"messageId\\\" = '{message_id}';
"
''')
print(stdout.read().decode())

ssh.close()
