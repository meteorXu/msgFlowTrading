#!/usr/bin/env python3
"""修复并验证三个问题."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【修复环节】\n")

# 1. 读取正确的 DATABASE_URL
print("1. 读取 DATABASE_URL...")
stdin, stdout, stderr = ssh.exec_command("grep '^DATABASE_URL=' /root/msgFlowWeb/.env")
db_url_line = stdout.read().decode('utf-8').strip()
print(f"找到: {db_url_line[:60]}...")

# 2. 修复 systemd service 配置
print("\n2. 修复 systemd 服务配置...")
service_content = f"""[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/app/msgflowtrading
EnvironmentFile=/root/msgFlowWeb/.env
Environment="MSGFLOW_API_BASE=https://msgflow.vip"
ExecStart=/usr/bin/python3 /app/msgflowtrading/msgflow_dynamic_worker.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

ssh.exec_command(f"cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'EOF'\n{service_content}\nEOF")[1].read()
print("✓ Service 配置已更新（使用 EnvironmentFile）")

# 3. 重启服务
print("\n3. 重启服务...")
ssh.exec_command("systemctl daemon-reload")[1].read()
ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
print("✓ 服务已重启")

import time
print("\n等待5秒让服务启动...")
time.sleep(5)

# 4. 验证服务状态
print("\n4. 验证服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager | head -15")
print(stdout.read().decode('utf-8'))

# 5. 查看最新日志
print("\n5. 最新运行日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 20 --no-pager")
print(stdout.read().decode('utf-8'))

ssh.close()

print("\n" + "="*60)
print("请等待1-2分钟后运行验证脚本查看结果")
print("="*60)
