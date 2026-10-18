#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

# 1. 恢复配置文件
print("1. 恢复配置")
stdin, stdout, stderr = ssh.exec_command('cp /opt/msgflow/msgflowtrading/sync_config.json /root/msgflowtrading/sync_config.json && cd /root/msgflowtrading && python3 -c "import json; print(len(json.load(open(\'sync_config.json\')).get(\'channels\',[])))"')
print(f"   频道数: {stdout.read().decode().strip()}")

# 2. 上传修复后的文件
print("2. 上传修复文件")
for fname in ['msgflow_dynamic_worker.py', 'ocr_image_pipeline.py']:
    with open(fname, 'r', encoding='utf-8') as f:
        content = f.read()
    sftp = ssh.open_sftp()
    with sftp.open(f'/root/msgflowtrading/{fname}', 'w') as f:
        f.write(content)
    sftp.close()
    print(f"   ✓ {fname}")

# 3. 重启服务
print("3. 重启服务")
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker && sleep 3 && systemctl is-active msgflow-dynamic-worker')
print(f"   状态: {stdout.read().decode().strip()}")

# 4. 测试 OCR
print("4. 测试壹霆频道 OCR")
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
        print(f'{mid[:40]}|{row[1]}')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId" = :m'), {'m': mid})
        conn.execute(text('INSERT INTO ocr_queue ("messageId", status, "createdAt", "updatedAt") VALUES (:m, \\'pending\\', NOW(), NOW())'), {'m': mid})
        conn.commit()
    else:
        print('未找到')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/ocr.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/ocr.py')
result = stdout.read().decode().strip()
print(f"   {result}")

print("5. 等待 OCR 处理 (20秒)...")
time.sleep(20)

print("6. OCR 日志")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '40 seconds ago' --no-pager | grep -iE 'OCR|download|image|complet' | tail -30")
print(stdout.read().decode())

ssh.close()
