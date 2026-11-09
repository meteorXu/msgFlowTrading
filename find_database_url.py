#!/usr/bin/env python3
"""Find DATABASE_URL on server."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【查找 DATABASE_URL】\n")

# 1. Check all .env files
print("1. 查找所有 .env 文件:")
stdin, stdout, stderr = ssh.exec_command("find /root -name '.env*' -type f 2>/dev/null")
env_files = stdout.read().decode('utf-8').strip().split('\n')
for f in env_files:
    if f:
        print(f"   {f}")

# 2. Check msgFlowWeb directory structure
print("\n2. msgFlowWeb 目录结构:")
stdin, stdout, stderr = ssh.exec_command("ls -la /root/ | grep -i msgflow")
print(stdout.read().decode('utf-8'))

# 3. Check if there's a PM2 or Docker setup
print("\n3. 检查 PM2/Docker 配置:")
stdin, stdout, stderr = ssh.exec_command("pm2 list 2>/dev/null || echo 'PM2 not found'")
print(stdout.read().decode('utf-8'))

# 4. Check environment variables in systemd
print("\n4. 检查现有 systemd 服务的环境变量:")
stdin, stdout, stderr = ssh.exec_command("systemctl list-units --type=service | grep -i msgflow")
print(stdout.read().decode('utf-8'))

# 5. Check for any running node processes
print("\n5. 检查运行中的 Node.js 进程:")
stdin, stdout, stderr = ssh.exec_command("ps aux | grep -i 'node\\|msgflow' | grep -v grep")
print(stdout.read().decode('utf-8'))

ssh.close()

print("\n需要确认:")
print("  - msgFlowWeb 是否部署在这台服务器上？")
print("  - 数据库是本地还是远程？")
print("  - DATABASE_URL 应该从哪里获取？")
