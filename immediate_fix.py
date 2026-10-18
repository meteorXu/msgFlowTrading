#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

# 1. 恢复所有文件
print("=== 恢复文件 ===")
stdin, stdout, stderr = ssh.exec_command('''
cd /opt/msgflow/msgflowtrading
for f in *.json *.db; do
    [ -f "$f" ] && cp -v "$f" /root/msgflowtrading/
done
''')
print(stdout.read().decode())

# 2. 验证配置
stdin, stdout, stderr = ssh.exec_command('grep -c "cmv9mib4q00jt2dc2pnmpccow" /root/msgflowtrading/sync_config.json')
print(f"\ncmv9mib4q00jt2dc2pnmpccow 在配置: {stdout.read().decode().strip()}")

# 3. 上传修复文件
print("\n=== 上传修复 ===")
for fname in ['msgflow_dynamic_worker.py', 'ocr_image_pipeline.py']:
    with open(fname, 'r', encoding='utf-8') as f:
        with ssh.open_sftp() as sftp:
            with sftp.open(f'/root/msgflowtrading/{fname}', 'w') as remote:
                remote.write(f.read())

# 4. 重启并拉取
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
time.sleep(3)

print("\n=== 手动拉取 ===")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && timeout 180 python3 msgflowtrading.py 2>&1')
for line in stdout.read().decode().split('\n'):
    if any(x in line for x in ['__BATCH_SUMMARY__', 'cmv9mib4q00jt2dc2pnmpccow', 'fetched', 'ERROR']):
        print(line)

# 5. 检查数据库
print("\n=== 数据库验证 ===")
script = """
import os
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
from sqlalchemy import create_engine, text
engine = create_engine(os.environ['DATABASE_URL'])
with engine.connect() as conn:
    r = conn.execute(text("SELECT COUNT(*), MAX(\\"createdAt\\") FROM messages WHERE \\"channelId\\"='cmv9mib4q00jt2dc2pnmpccow'"))
    row = r.fetchone()
    print(f'{row[0]}条, 最新: {row[1]}')
"""
with ssh.open_sftp() as sftp:
    with sftp.open('/tmp/db.py', 'w') as f:
        f.write(script)

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/db.py')
print(stdout.read().decode())

# 6. OCR测试
print("\n=== OCR测试 ===")
ocr = """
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
        print(f'找到: {mid}')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId"=:m'), {'m':mid})
        conn.execute(text('INSERT INTO ocr_queue ("messageId",status,"createdAt","updatedAt") VALUES(:m,\\'pending\\',NOW(),NOW())'), {'m':mid})
        conn.commit()
"""
with ssh.open_sftp() as sftp:
    with sftp.open('/tmp/ocr.py', 'w') as f:
        f.write(ocr)

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/ocr.py')
ocr_out = stdout.read().decode()
print(ocr_out)

if '找到' in ocr_out:
    time.sleep(25)
    stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '40s ago' --no-pager | grep -iE 'OCR|download|image' | tail -20")
    print("\n=== OCR日志 ===")
    print(stdout.read().decode())

# 清理
stdin, stdout, stderr = ssh.exec_command('rm -f /tmp/*.py')
stdout.read()

ssh.close()
print("\n完成")
