#!/usr/bin/env python3
import os
import paramiko

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

print("=== lark-cli 状态 ===")
stdin, stdout, stderr = ssh.exec_command('lark-cli doctor')
print(stdout.read().decode('utf-8'))

print("\n=== 测试消息拉取 ===")
stdin, stdout, stderr = ssh.exec_command('cd /app/msgflowtrading && timeout 30 python3 msgflowtrading.py 2>&1 | tail -50')
output = stdout.read().decode('utf-8')
print(output)

ssh.close()
