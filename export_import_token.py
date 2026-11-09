#!/usr/bin/env python3
"""
导出本地 lark-cli token 并导入到服务器
"""

import os
import paramiko
import subprocess
import json

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

# 1. 从本地导出 token
print("=== 导出本地 token ===")
result = subprocess.run(
    ["lark-cli", "auth", "export", "--json"],
    capture_output=True,
    text=True
)

if result.returncode != 0:
    print("导出失败，尝试另一种方式...")
    result = subprocess.run(
        ["lark-cli", "auth", "status", "--json"],
        capture_output=True,
        text=True
    )

print(result.stdout)
token_data = result.stdout

# 2. 连接服务器
print("\n=== 连接服务器 ===")
ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

# 3. 导入 token 到服务器
print("\n=== 导入 token 到服务器 ===")
stdin, stdout, stderr = ssh.exec_command('lark-cli auth import --json -')
stdin.write(token_data)
stdin.channel.shutdown_write()
output = stdout.read().decode('utf-8')
error = stderr.read().decode('utf-8')
print(output or error)

# 4. 验证
print("\n=== 验证服务器授权 ===")
stdin, stdout, stderr = ssh.exec_command('lark-cli doctor')
print(stdout.read().decode('utf-8'))

# 5. 测试运行
print("\n=== 测试运行 msgflowtrading ===")
stdin, stdout, stderr = ssh.exec_command('cd /app/msgflowtrading && timeout 10 python3 msgflowtrading.py || true')
output = stdout.read().decode('utf-8')
print(output[-500:] if len(output) > 500 else output)

ssh.close()
print("\n✅ 完成")
