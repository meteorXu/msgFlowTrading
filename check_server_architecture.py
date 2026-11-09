#!/usr/bin/env python3
"""确认服务器架构和数据库位置."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【服务器架构确认】\n")

# 1. 检查目录结构
print("1. 服务器目录:")
stdin, stdout, stderr = ssh.exec_command("ls -la /root/")
print(stdout.read().decode('utf-8'))

# 2. 检查是否有数据库在本地运行
print("\n2. 数据库服务:")
stdin, stdout, stderr = ssh.exec_command("systemctl list-units --type=service | grep -E 'postgres|mysql'")
db = stdout.read().decode('utf-8').strip()
print(db if db else "无数据库服务运行")

# 3. 检查 msgflowtrading 目录下的环境配置
print("\n3. msgflowtrading 配置文件:")
stdin, stdout, stderr = ssh.exec_command("ls -la /app/msgflowtrading/*.json /app/msgflowtrading/.env 2>&1 | head -10")
print(stdout.read().decode('utf-8'))

# 4. 查看 ingest_client.py 中的数据库配置
print("\n4. ingest_client.py 数据库配置:")
stdin, stdout, stderr = ssh.exec_command("grep -n 'DATABASE_URL\\|get_database_url\\|postgresql://' /app/msgflowtrading/ingest_client.py | head -10")
print(stdout.read().decode('utf-8'))

ssh.close()

print("\n需要确认:")
print("1. DATABASE_URL 应该配置在哪里？")
print("2. 数据库是远程的还是本地的？")
print("3. msgFlowWeb 是否也部署在这台服务器？")
