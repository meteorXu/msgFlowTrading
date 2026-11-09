#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import paramiko
import sys

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

try:
    print('连接生产服务器...')
    client.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'], timeout=15)

    # SQL 更新命令
    updates = [
        ("复盘哥", "短线"),
        ("博弈大师", "短线"),
        ("私募机构圈", "中长线"),
        ("价值投资", "中长线"),
        ("大成路", "盘面分析"),
    ]

    for channel_pattern, style in updates:
        sql = f"UPDATE \\\"Channel\\\" SET \\\"investmentStyle\\\" = '{style}' WHERE name LIKE '%{channel_pattern}%' AND \\\"isActive\\\" = true;"
        cmd = f"docker exec msgflow-postgres psql -U msgflow -d msgflow -c \"{sql}\""

        stdin, stdout, stderr = client.exec_command(cmd, timeout=30)
        result = stdout.read().decode('utf-8')
        print(f'{channel_pattern} -> {style}: {result.strip()}')

    # 验证
    print('\n=== 验证结果 ===')
    verify_sql = 'SELECT name, \\"investmentStyle\\", weight FROM \\"Channel\\" WHERE \\"investmentStyle\\" IS NOT NULL ORDER BY weight DESC;'
    verify_cmd = f"docker exec msgflow-postgres psql -U msgflow -d msgflow -c \"{verify_sql}\""

    stdin, stdout, stderr = client.exec_command(verify_cmd, timeout=30)
    result = stdout.read().decode('utf-8')
    print(result)

except Exception as e:
    print(f'错误: {e}', file=sys.stderr)
    sys.exit(1)
finally:
    client.close()
