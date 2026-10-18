#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

# 验证配置已恢复
stdin, stdout, stderr = ssh.exec_command("cd /root/msgflowtrading && python3 -c \"import json; c=json.load(open('sync_config.json')); print(len(c.get('channels',[])))\"")
channel_count = stdout.read().decode().strip()
print(f"配置: {channel_count} 个频道")

# 查找并加入 OCR 队列
script = """
from sqlalchemy import create_engine, text
DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)
with engine.connect() as conn:
    result = conn.execute(text('''
        SELECT m."messageId", m."createdAt"
        FROM messages m
        WHERE m."channelId" = 'cmqb1nnja000t9wilklpw15k4'
        AND m."createdAt" >= '2026-10-15 21:30:00'
        AND m."createdAt" <= '2026-10-15 21:45:00'
        AND m."imageKeys" IS NOT NULL
        AND m."imageKeys" != '[]'
        LIMIT 1
    '''))
    row = result.fetchone()
    if not row:
        print('未找到')
        exit(1)
    message_id = row[0]
    print(f'{message_id}|{row[1]}')
    conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :mid'), {'mid': message_id})
    conn.execute(text('INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt") VALUES (:mid, \\'pending\\', NOW(), NOW())'), {'mid': message_id})
    conn.commit()
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/ocr_test.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/ocr_test.py')
result = stdout.read().decode().strip()
print(f"消息: {result}")

time.sleep(15)

stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '30 seconds ago' --no-pager | grep -iE 'OCR|download|image|complet' | tail -20")
print("\nOCR日志:")
print(stdout.read().decode())

ssh.close()
