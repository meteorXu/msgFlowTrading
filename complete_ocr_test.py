#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

# 1. 恢复配置
print("=== 恢复配置 ===")
stdin, stdout, stderr = ssh.exec_command('cp /opt/msgflow/msgflowtrading/sync_config.json /root/msgflowtrading/sync_config.json')
stdout.read()

# 2. 上传修复后的文件
with open('msgflow_dynamic_worker.py', 'r', encoding='utf-8') as f:
    worker = f.read()
with open('ocr_image_pipeline.py', 'r', encoding='utf-8') as f:
    ocr = f.read()

sftp = ssh.open_sftp()
with sftp.open('/root/msgflowtrading/msgflow_dynamic_worker.py', 'w') as f:
    f.write(worker)
with sftp.open('/root/msgflowtrading/ocr_image_pipeline.py', 'w') as f:
    f.write(ocr)
sftp.close()
print("✓ 已上传文件")

# 3. 重启服务
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
time.sleep(3)
print("✓ 已重启服务")

# 4. 查找壹霆消息并加入 OCR 队列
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
    if row:
        message_id = row[0]
        print(f'消息: {message_id} | {row[1]}')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :mid'), {'mid': message_id})
        conn.execute(text('INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt") VALUES (:mid, \\'pending\\', NOW(), NOW())'), {'mid': message_id})
        conn.commit()
        print('✓ 已加入 OCR 队列')
    else:
        print('未找到消息')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/ocr.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/ocr.py')
print(stdout.read().decode())

# 5. 等待 OCR 处理
print("\n等待 20 秒让 OCR 处理...")
time.sleep(20)

# 6. 查看 OCR 日志
print("\n=== OCR 日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '40 seconds ago' --no-pager | grep -iE 'OCR|download|image|complet' | tail -30")
print(stdout.read().decode())

ssh.close()
