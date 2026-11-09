#!/usr/bin/env python3
"""Find DATABASE_URL from msgFlowWeb service on server."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【查找 msgFlowWeb 的 DATABASE_URL】\n")

# 1. Check msgflow-webhook service environment
print("1. msgflow-webhook 服务环境变量:")
stdin, stdout, stderr = ssh.exec_command("systemctl cat msgflow-webhook")
print(stdout.read().decode('utf-8'))

# 2. Find all environment files in /opt
print("\n2. 查找 /opt 目录下的环境文件:")
stdin, stdout, stderr = ssh.exec_command("find /opt -name '*.env' -o -name '.env*' 2>/dev/null")
env_files = stdout.read().decode('utf-8').strip()
print(env_files if env_files else "未找到")

# 3. Check webhook working directory
print("\n3. webhook 工作目录:")
stdin, stdout, stderr = ssh.exec_command("ls -la /app/msgflowtrading/")
print(stdout.read().decode('utf-8')[:500])

# 4. Try to find DATABASE_URL in webhook directory
print("\n4. 查找 webhook 目录中的 DATABASE_URL:")
stdin, stdout, stderr = ssh.exec_command("grep -r 'DATABASE_URL' /opt/msgflow/ 2>/dev/null | head -5")
print(stdout.read().decode('utf-8'))

ssh.close()
