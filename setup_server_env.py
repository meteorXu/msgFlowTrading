#!/usr/bin/env python3
"""在服务器上创建 .env 并配置完整环境."""
import os
import paramiko
import sys
from pathlib import Path

# 从本地读取 DATABASE_URL
local_env = Path("E:/msgflow/msgFlowWeb/.env.production")
if not local_env.exists():
    local_env = Path("E:/msgflow/msgFlowWeb/.env.local")

if not local_env.exists():
    print("❌ 本地找不到 .env 文件")
    print("请提供 DATABASE_URL")
    sys.exit(1)

with open(local_env) as f:
    env_content = f.read()

db_url = None
for line in env_content.split('\n'):
    if line.startswith('DATABASE_URL='):
        db_url = line.strip()
        break

if not db_url:
    print("❌ .env 中找不到 DATABASE_URL")
    sys.exit(1)

print(f"找到 DATABASE_URL: {db_url[:60]}...")

# 连接服务器
ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

# 1. 在 msgflowtrading 目录创建 .env
print("\n1. 创建服务器 .env 文件...")
ssh.exec_command(f"cat > /app/msgflowtrading/.env << 'EOF'\n{db_url}\nEOF")[1].read()
print("✓ .env 已创建")

# 2. 更新 systemd 服务配置
print("\n2. 更新 systemd 服务...")
service_content = """[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/app/msgflowtrading
EnvironmentFile=/app/msgflowtrading/.env
Environment="MSGFLOW_API_BASE=https://msgflow.vip"
ExecStart=/usr/bin/python3 /app/msgflowtrading/msgflow_dynamic_worker.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

ssh.exec_command(f"cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'EOF'\n{service_content}\nEOF")[1].read()
ssh.exec_command("systemctl daemon-reload")[1].read()
ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
print("✓ 服务已重启")

import time
time.sleep(3)

# 3. 验证
print("\n3. 验证服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager | head -15")
print(stdout.read().decode('utf-8'))

print("\n4. 查看运行日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 20 --no-pager")
print(stdout.read().decode('utf-8'))

ssh.close()
print("\n✓ 配置完成，等待1-2分钟后验证功能")
