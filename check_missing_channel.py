#!/usr/bin/env python3
import paramiko
import json

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password='Xulx1108')

script = """
import sys
sys.path.insert(0, '/root/msgflowtrading')
from sqlalchemy import create_engine, text
import json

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
        channel_info = {
            'id': row[0],
            'name': row[1],
            'chatId': row[2]
        }
        print(json.dumps(channel_info, ensure_ascii=False))
    else:
        print('{}')
"""

sftp = ssh.open_sftp()
with sftp.open('/tmp/get_channel.py', 'w') as f:
    f.write(script)
sftp.close()

stdin, stdout, stderr = ssh.exec_command('cd /root/msgflowtrading && python3 /tmp/get_channel.py')
channel_json = stdout.read().decode().strip()

if channel_json and channel_json != '{}':
    channel = json.loads(channel_json)
    print(f"频道: {channel['name']}")
    print(f"ID: {channel['id']}")
    print(f"chatId: {channel['chatId']}")

    # 下载 sync_config.json
    sftp = ssh.open_sftp()
    with sftp.open('/root/msgflowtrading/sync_config.json', 'r') as f:
        config = json.load(f)

    print(f"\n当前配置中有 {len(config['channels'])} 个频道")

    # 检查是否已存在
    exists = any(c['id'] == channel['id'] for c in config['channels'])
    if exists:
        print("频道已在配置中")
    else:
        print("频道不在配置中，需要添加")

        # 添加频道
        new_channel = {
            'id': channel['id'],
            'name': channel['name'],
            'chat_id': channel['chatId']
        }
        config['channels'].append(new_channel)

        # 上传更新后的配置
        with sftp.open('/root/msgflowtrading/sync_config.json', 'w') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)

        print(f"✓ 已添加频道到配置文件，现在共 {len(config['channels'])} 个频道")

    sftp.close()
else:
    print("未找到频道")

ssh.close()
