#!/usr/bin/env python3
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

print("=== 恢复所有被删除的文件 ===")
stdin, stdout, stderr = ssh.exec_command('''
cd /opt/msgflow/msgflowtrading
for f in *.json *.db; do
    [ -f "$f" ] && cp -v "$f" /root/msgflowtrading/ 2>&1
done
''')
print(stdout.read().decode())

print("\n=== 上传修复文件 ===")
for fname in ['msgflow_dynamic_worker.py', 'ocr_image_pipeline.py']:
    with open(fname, 'r', encoding='utf-8') as f:
        sftp = ssh.open_sftp()
        with sftp.open(f'/root/msgflowtrading/{fname}', 'w') as remote:
            remote.write(f.read())
        sftp.close()
print("已上传")

print("\n=== 重启服务 ===")
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
time.sleep(5)

print("\n=== 手动拉取消息 ===")
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && timeout 120 python3 msgflowtrading.py 2>&1')
for line in stdout.read().decode().split('\n'):
    if '__BATCH_SUMMARY__' in line:
        print(line)

print("\n=== 验证 cmv9mib4q00jt2dc2pnmpccow 和壹霆 OCR ===")
script = """
import sys, os
sys.path.insert(0, '/root/msgflowtrading')
os.environ['DATABASE_URL'] = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
from sqlalchemy import create_engine, text
engine = create_engine(os.environ['DATABASE_URL'])
with engine.connect() as conn:
    r = conn.execute(text("SELECT COUNT(*), MAX(\\"createdAt\\") FROM messages WHERE \\"channelId\\"='cmv9mib4q00jt2dc2pnmpccow'"))
    row = r.fetchone()
    print(f'cmv9mib4q00jt2dc2pnmpccow: {row[0]}条, 最新:{row[1]}')
    r = conn.execute(text("SELECT \\"messageId\\" FROM messages WHERE \\"channelId\\"='cmqb1nnja000t9wilklpw15k4' AND \\"createdAt\\">='2026-10-15 21:30:00' AND \\"createdAt\\"<='2026-10-15 21:45:00' AND \\"imageKeys\\" IS NOT NULL AND \\"imageKeys\\"!='[]' LIMIT 1"))
    row = r.fetchone()
    if row:
        mid = row[0]
        print(f'壹霆: {mid[:40]}')
        conn.execute(text('DELETE FROM ocr_queue WHERE "messageId"=:m'), {'m':mid})
        conn.execute(text('INSERT INTO ocr_queue ("messageId",status,"createdAt","updatedAt") VALUES(:m,\\'pending\\',NOW(),NOW())'), {'m':mid})
        conn.commit()
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/final.py', 'w') as f:
    f.write(script)
sftp.close()
stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/final.py')
print(stdout.read().decode())

time.sleep(20)
print("\n=== OCR日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '40 seconds ago' --no-pager | grep -iE 'OCR|download|complet|image' | tail -15")
print(stdout.read().decode())

stdin, stdout, stderr = ssh.exec_command('rm -f /tmp/*.py /root/msgflowtrading/_notify_*.json')
stdout.read()

ssh.close()
print("完成")
