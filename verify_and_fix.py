#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

# 1. 恢复配置
print("恢复配置...")
stdin, stdout, stderr = ssh.exec_command('cp /opt/msgflow/msgflowtrading/sync_config.json /root/msgflowtrading/sync_config.json')
stdout.read()

# 2. 上传修复文件
for fname in ['msgflow_dynamic_worker.py', 'ocr_image_pipeline.py']:
    with open(fname, 'r', encoding='utf-8') as f:
        content = f.read()
    sftp = ssh.open_sftp()
    with sftp.open(f'/root/msgflowtrading/{fname}', 'w') as f:
        f.write(content)
    sftp.close()
print("上传完成")

# 3. 重启服务
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
time.sleep(3)
print("服务重启")

# 4. 手动拉取消息
print("手动拉取...")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && timeout 120 python3 msgflowtrading.py 2>&1')
output = stdout.read().decode()
for line in output.split('\n'):
    if '__BATCH_SUMMARY__' in line:
        print(line)

# 5. 验证数据库
script = """
import sys
sys.path.insert(0, '/root/msgflowtrading')
import os
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
from sqlalchemy import create_engine, text
engine = create_engine(os.environ['DATABASE_URL'])
with engine.connect() as conn:
    r = conn.execute(text("SELECT COUNT(*), MAX(\\"createdAt\\") FROM messages WHERE \\"channelId\\"='cmv9mib4q00jt2dc2pnmpccow'"))
    row = r.fetchone()
    print(f'{row[0]}条,最新:{row[1]}')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/v.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/v.py')
print("cmv9mib4q00jt2dc2pnmpccow:", stdout.read().decode().strip())

# 6. 测试壹霆 OCR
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
        print(mid[:40])
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId"=:m'), {'m':mid})
        conn.execute(text('INSERT INTO ocr_queue ("messageId",status,"createdAt","updatedAt") VALUES(:m,\\'pending\\',NOW(),NOW())'), {'m':mid})
        conn.commit()
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/ocr.py', 'w') as f:
    f.write(script2)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/ocr.py')
msg_id = stdout.read().decode().strip()
if msg_id:
    print(f"壹霆OCR测试: {msg_id}")
    time.sleep(15)
    stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '30 seconds ago' --no-pager | grep -iE 'OCR|download|complet' | tail -10")
    print(stdout.read().decode())

ssh.close()
