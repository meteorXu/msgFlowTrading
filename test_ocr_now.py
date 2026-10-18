#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

script = """
import sys
sys.path.insert(0, '/root/msgflowtrading')
from sqlalchemy import create_engine, text
import os

DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)

with engine.connect() as conn:
    result = conn.execute(text('''
        SELECT m.id, m."messageId", m."imageKeys", m."createdAt"
        FROM messages m
        JOIN channels c ON m."channelId" = c.id
        WHERE c.name = '壹霆'
        AND m."createdAt" >= '2026-10-15 21:00:00'
        AND m."createdAt" <= '2026-10-15 22:00:00'
        AND m."imageKeys" IS NOT NULL
        AND m."imageKeys" != '[]'
        ORDER BY m."createdAt"
        LIMIT 1
    '''))

    row = result.fetchone()
    if not row:
        print('未找到消息')
        exit(1)

    message_id = row[1]
    print(f'找到消息: {message_id}')
    print(f'时间: {row[3]}')

    conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :mid'), {'mid': message_id})
    conn.execute(text('''
        INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt")
        VALUES (:mid, 'pending', NOW(), NOW())
    '''), {'mid': message_id})
    conn.commit()

    print('✓ 已加入 OCR 队列')
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/reprocess.py', 'w') as f:
    f.write(script)
sftp.close()

print("=== 重新处理壹霆消息 ===")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/reprocess.py')
print(stdout.read().decode())

print("\n等待15秒让OCR处理...")
time.sleep(15)

print("\n=== OCR日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '30 seconds ago' --no-pager | grep -iE 'OCR|download|image|completed' | tail -30")
print(stdout.read().decode())

ssh.close()
