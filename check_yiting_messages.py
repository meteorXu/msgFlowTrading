#!/usr/bin/env python3
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

script = """from sqlalchemy import create_engine, text
DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)
with engine.connect() as conn:
    r = conn.execute(text("SELECT id, name FROM channels WHERE name='壹霆'"))
    row = r.fetchone()
    if not row:
        print('壹霆频道不存在')
        exit(1)
    cid = row[0]
    print(f'频道: {row[1]} ({cid})')

    r = conn.execute(text('SELECT COUNT(*), MAX("createdAt") FROM messages WHERE "channelId" = :c'), {'c': cid})
    row = r.fetchone()
    print(f'总消息: {row[0]}, 最新: {row[1]}')

    r = conn.execute(text('''SELECT COUNT(*) FROM messages WHERE "channelId" = :c
        AND "imageKeys" IS NOT NULL AND "imageKeys" != '[]' AND "imageKeys" != '{}' '''), {'c': cid})
    print(f'带图片: {r.fetchone()[0]}')

    r = conn.execute(text('''SELECT "messageId", "createdAt", LEFT(content, 40) FROM messages
        WHERE "channelId" = :c AND "createdAt" >= '2026-10-15 21:00:00' AND "createdAt" <= '2026-10-15 22:00:00'
        AND "imageKeys" IS NOT NULL AND "imageKeys" != '[]' ORDER BY "createdAt" LIMIT 3'''), {'c': cid})
    print('10/15 21:00-22:00 带图片消息:')
    for row in r:
        print(f'  {row[0][:40]} | {row[1]} | {row[2]}')
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/check.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/check.py')
print(stdout.read().decode())
err = stderr.read().decode()
if err:
    print('错误:', err)

ssh.close()
