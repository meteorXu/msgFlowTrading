#!/usr/bin/env python3
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

script = """
import sys
sys.path.insert(0, '/root/msgflowtrading')
from sqlalchemy import create_engine, text

DATABASE_URL = 'postgresql://msgflow:SWTmtakIR2eA3-oHWc7WuDpuMpAiKSAGe21hi4xE-qc@localhost:5432/msgflow'
engine = create_engine(DATABASE_URL)

with engine.connect() as conn:
    result = conn.execute(text('''
        SELECT id, name, "chatId"
        FROM channels
        WHERE id = 'cmv9mib4q00jt2dc2pnmpccow'
    '''))
    row = result.fetchone()
    if row:
        print(f'频道: {row[1]}')
        print(f'chatId: {row[2]}')
        chat_id = row[2]
    else:
        print('频道未找到')
        exit(1)

    result = conn.execute(text('''
        SELECT COUNT(*), MAX("createdAt")
        FROM messages
        WHERE "channelId" = 'cmv9mib4q00jt2dc2pnmpccow'
    '''))
    row = result.fetchone()
    print(f'总消息数: {row[0]}')
    print(f'最新消息时间: {row[1]}')

    result = conn.execute(text('''
        SELECT "messageId", "createdAt", LEFT(content, 50)
        FROM messages
        WHERE "channelId" = 'cmv9mib4q00jt2dc2pnmpccow'
        ORDER BY "createdAt" DESC
        LIMIT 5
    '''))
    print('\\n最近5条消息:')
    for row in result:
        print(f'{row[1]} | {row[2]}')
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/check_channel.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/check_channel.py')
print(stdout.read().decode())

print("\n=== 检查配置文件中的频道 ===")
stdin, stdout, stderr = ssh.exec_command("cd /root/msgflowtrading && grep -A2 'cmv9mib4q00jt2dc2pnmpccow' sync_config.json || echo '未找到频道配置'")
print(stdout.read().decode())

print("\n=== 最近拉取日志 ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '20 minutes ago' --no-pager | grep -E 'fetched=|Batch done|Task.*exit=' | tail -30")
print(stdout.read().decode())

ssh.close()
