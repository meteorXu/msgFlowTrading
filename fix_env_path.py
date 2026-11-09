#!/usr/bin/env python3
"""找到 .env 文件并修复服务配置."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

# 1. 找到 .env 文件
print("1. 查找 .env 文件...")
stdin, stdout, stderr = ssh.exec_command("find /root -name '.env' -type f 2>/dev/null | grep -v node_modules")
env_files = stdout.read().decode('utf-8').strip().split('\n')
print("找到的 .env 文件:")
for f in env_files:
    if f:
        print(f"  {f}")

# 2. 检查每个 .env 是否包含 DATABASE_URL
print("\n2. 检查 DATABASE_URL...")
db_url = None
env_file = None
for f in env_files:
    if f:
        stdin, stdout, stderr = ssh.exec_command(f"grep '^DATABASE_URL=' {f} 2>/dev/null")
        result = stdout.read().decode('utf-8').strip()
        if result:
            db_url = result
            env_file = f
            print(f"✓ 在 {f} 找到 DATABASE_URL")
            break

if not db_url:
    print("✗ 未找到 DATABASE_URL，检查 msgFlowWeb 配置...")
    stdin, stdout, stderr = ssh.exec_command("cd /root && ls -la | grep -i msgflow")
    print(stdout.read().decode('utf-8'))
    ssh.close()
    exit(1)

# 3. 创建新的 systemd 服务配置
print(f"\n3. 使用 {env_file} 配置服务...")
service_content = f"""[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/app/msgflowtrading
EnvironmentFile={env_file}
Environment="MSGFLOW_API_BASE=https://msgflow.vip"
ExecStart=/usr/bin/python3 /app/msgflowtrading/msgflow_dynamic_worker.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

ssh.exec_command(f"cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'EOF'\n{service_content}\nEOF")[1].read()

# 4. 重启服务
ssh.exec_command("systemctl daemon-reload")[1].read()
ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()

import time
time.sleep(3)

# 5. 检查状态
print("\n4. 服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager | head -20")
print(stdout.read().decode('utf-8'))

print("\n5. 最新日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 15 --no-pager")
print(stdout.read().decode('utf-8'))

ssh.close()
