#!/usr/bin/env python3
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

script = """from sqlalchemy import create_engine, text
DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)
with engine.connect() as conn:
    r = conn.execute(text("SELECT id, name FROM channels WHERE name LIKE '%霆%'"))
    print('壹霆频道:')
    for row in r:
        print(f'  {row[0]} | {row[1]}')
        r2 = conn.execute(text('SELECT COUNT(*), MAX("createdAt") FROM messages WHERE "channelId" = :cid'), {'cid': row[0]})
        row2 = r2.fetchone()
        print(f'  消息: {row2[0]}, 最新: {row2[1]}')
        r3 = conn.execute(text('SELECT COUNT(*) FROM messages WHERE "channelId" = :cid AND "imageKeys" IS NOT NULL AND "imageKeys" != \\'[]\\' AND "imageKeys" != \\'{}\\''), {'cid': row[0]})
        print(f'  带图片: {r3.fetchone()[0]}')
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/v.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/v.py')
print(stdout.read().decode())

ssh.close()
