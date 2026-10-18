#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

print("=== 1. 恢复配置 ===")
stdin, stdout, stderr = ssh.exec_command('cp /opt/msgflow/msgflowtrading/sync_config.json /root/msgflowtrading/sync_config.json')
stdout.read()
print("配置已恢复")

print("\n=== 2. 上传修复文件 ===")
for fname in ['msgflow_dynamic_worker.py', 'ocr_image_pipeline.py']:
    with open(fname, 'r', encoding='utf-8') as f:
        content = f.read()
    sftp = ssh.open_sftp()
    with sftp.open(f'/root/msgflowtrading/{fname}', 'w') as f:
        f.write(content)
    sftp.close()
print("文件已上传")

print("\n=== 3. 重启服务 ===")
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
time.sleep(5)
print("服务已重启")

print("\n=== 4. 手动拉取消息 ===")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && timeout 120 python3 msgflowtrading.py 2>&1')
output = stdout.read().decode()
for line in output.split('\n'):
    if '__BATCH_SUMMARY__' in line:
        print(line)

print("\n=== 5. 检查 cmv9mib4q00jt2dc2pnmpccow ===")
script1 = """
import sys
sys.path.insert(0, '/root/msgflowtrading')
import os
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
from sqlalchemy import create_engine, text
engine = create_engine(os.environ['DATABASE_URL'])
with engine.connect() as conn:
    r = conn.execute(text("SELECT COUNT(*), MAX(\\"createdAt\\") FROM messages WHERE \\"channelId\\"='cmv9mib4q00jt2dc2pnmpccow'"))
    row = r.fetchone()
    print(f'{row[0]} messages, latest: {row[1]}')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/check1.py', 'w') as f:
    f.write(script1)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/check1.py')
print(stdout.read().decode())

print("\n=== 6. 壹霆 OCR 测试 ===")
script2 = """
import sys
sys.path.insert(0, '/root/msgflowtrading')
import os
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
from sqlalchemy import create_engine, text
engine = create_engine(os.environ['DATABASE_URL'])
with engine.connect() as conn:
    r = conn.execute(text('''SELECT "messageId" FROM messages WHERE "channelId"='cmqb1nnja000t9wilklpw15k4'
        AND "createdAt">='2026-10-15 21:30:00' AND "createdAt"<='2026-10-15 21:45:00'
        AND "imageKeys" IS NOT NULL AND "imageKeys"!='[]' LIMIT 1'''))
    row = r.fetchone()
    if row:
        mid = row[0]
        print(f'Found: {mid[:40]}')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId"=:m'), {'m':mid})
        conn.execute(text('INSERT INTO ocr_queue ("messageId",status,"createdAt","updatedAt") VALUES(:m,\\'pending\\',NOW(),NOW())'), {'m':mid})
        conn.commit()
        print('Added to OCR queue')
    else:
        print('No message found')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/check2.py', 'w') as f:
    f.write(script2)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/check2.py')
result = stdout.read().decode()
print(result)

if 'Found:' in result:
    print("\n等待 OCR 处理 (20秒)...")
    time.sleep(20)

    print("\n=== 7. OCR 日志 ===")
    stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '40 seconds ago' --no-pager | grep -iE 'OCR|download|complet|image' | tail -20")
    log = stdout.read().decode()
    if log.strip():
        print(log)
    else:
        print("无 OCR 活动日志")

print("\n=== 8. 清理临时文件 ===")
stdin, stdout, stderr = ssh.exec_command('rm -f /tmp/check*.py /tmp/*.py /root/msgflowtrading/_notify_*.json')
stdout.read()
print("已清理")

ssh.close()
print("\n所有任务完成")
