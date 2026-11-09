#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

# 检查两个目录的 sync_config.json
print("=== /app/msgflowtrading/sync_config.json 频道数 ===")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && python3 -c \"import json; c=json.load(open('sync_config.json')); print(f'{len(c[\\\"channels\\\"])} channels'); print('cmv9mib4q00jt2dc2pnmpccow' in [ch['id'] for ch in c['channels']])\"")
print(stdout.read().decode())

print("\n=== /app/msgflowtrading/sync_config.json 频道数 ===")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && python3 -c \"import json; c=json.load(open('sync_config.json')); print(f'{len(c[\\\"channels\\\"])} channels'); print('cmv9mib4q00jt2dc2pnmpccow' in [ch['id'] for ch in c['channels']])\"")
print(stdout.read().decode())

print("\n=== 检查消息数据库记录 ===")
script = """
import os
from sqlalchemy import create_engine, text
DATABASE_URL = os.environ['DATABASE_URL']
engine = create_engine(DATABASE_URL)
with engine.connect() as conn:
    result = conn.execute(text("SELECT COUNT(*), MAX(\\"createdAt\\") FROM messages WHERE \\"channelId\\" = 'cmv9mib4q00jt2dc2pnmpccow'"))
    row = result.fetchone()
    print(f'频道 cmv9mib4q00jt2dc2pnmpccow: {row[0]} 条消息, 最新: {row[1]}')
"""
sftp = ssh.open_sftp()
with sftp.open('/tmp/check.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /app/msgflowtrading && python3 /tmp/check.py')
print(stdout.read().decode())

ssh.close()
