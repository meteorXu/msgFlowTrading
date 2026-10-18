#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

print("=== 1. 验证配置 ===")
stdin, stdout, stderr = ssh.exec_command("cd /root/msgflowtrading && ls -lh sync_config.json")
print(stdout.read().decode().strip())

print("\n=== 2. 查找壹霆消息 ===")
script = """from sqlalchemy import create_engine, text
DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)
with engine.connect() as conn:
    r = conn.execute(text(\"\"\"SELECT m."messageId", m."createdAt" FROM messages m
        WHERE m."channelId" = 'cmqb1nnja000t9wilklpw15k4'
        AND m."createdAt" >= '2026-10-15 21:30:00' AND m."createdAt" <= '2026-10-15 21:45:00'
        AND m."imageKeys" IS NOT NULL AND m."imageKeys" != '[]' LIMIT 1\"\"\"))
    row = r.fetchone()
    if row:
        mid = row[0]
        print(f'{mid}')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :m'), {'m': mid})
        conn.execute(text('INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt") VALUES (:m, \\'pending\\', NOW(), NOW())'), {'m': mid})
        conn.commit()
    else:
        print('NOTFOUND')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/t.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/t.py')
msg = stdout.read().decode().strip()
print(f"消息: {msg[:60]}")

if msg == 'NOTFOUND':
    print("未找到测试消息")
    ssh.close()
    exit(1)

print("\n=== 3. 等待 OCR 处理 (20秒) ===")
time.sleep(20)

print("\n=== 4. OCR 日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '40 seconds ago' --no-pager | tail -50")
print(stdout.read().decode())

ssh.close()
