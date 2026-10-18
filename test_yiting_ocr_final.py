#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

script = """
from sqlalchemy import create_engine, text
DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)

with engine.connect() as conn:
    result = conn.execute(text('''
        SELECT m."messageId", m."imageKeys", m."createdAt"
        FROM messages m
        WHERE m."channelId" = 'cmqb1nnja000t9wilklpw15k4'
        AND m."createdAt" >= '2026-10-15 21:30:00'
        AND m."createdAt" <= '2026-10-15 21:45:00'
        AND m."imageKeys" IS NOT NULL
        AND m."imageKeys" != '[]'
        ORDER BY m."createdAt"
        LIMIT 1
    '''))
    row = result.fetchone()
    if not row:
        print('未找到消息')
        exit(1)

    message_id = row[0]
    print(f'消息: {message_id}')
    print(f'时间: {row[2]}')

    conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :mid'), {'mid': message_id})
    conn.execute(text('''
        INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt")
        VALUES (:mid, 'pending', NOW(), NOW())
    '''), {'mid': message_id})
    conn.commit()
    print('✓ 已加入 OCR 队列')
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/test_ocr.py', 'w') as f:
    f.write(script)
sftp.close()

print("=== 查找并加入 OCR 队列 ===")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/test_ocr.py')
print(stdout.read().decode())

print("\n等待 15 秒让 OCR 处理...")
time.sleep(15)

print("\n=== OCR 日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '30 seconds ago' --no-pager | grep -iE 'OCR|download|image|complete' | tail -25")
print(stdout.read().decode())

ssh.close()
