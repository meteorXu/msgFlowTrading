#!/usr/bin/env python3
"""Fix server OCR issues - install Pillow, configure DATABASE_URL, restart worker."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【修复服务器 OCR】\n")

# 1. Install Pillow
print("1. 安装 Pillow (图片处理库)...")
stdin, stdout, stderr = ssh.exec_command("pip3 install Pillow")
print(stdout.read().decode('utf-8'))

# 2. Verify Pillow installation
print("\n2. 验证 Pillow 安装:")
stdin, stdout, stderr = ssh.exec_command("python3 -c 'from PIL import Image; print(\"Pillow installed successfully\")'")
print(stdout.read().decode('utf-8'))

# 3. Find DATABASE_URL
print("\n3. 查找 DATABASE_URL 配置:")
stdin, stdout, stderr = ssh.exec_command("find /root -name '.env*' -type f 2>/dev/null | xargs grep -l 'DATABASE_URL' 2>/dev/null")
env_files = stdout.read().decode('utf-8').strip().split('\n')
print("找到的 .env 文件:")
for f in env_files:
    if f:
        print(f"  {f}")

# 4. Get DATABASE_URL from msgFlowWeb
print("\n4. 读取 DATABASE_URL:")
db_url_line = None
for env_file in env_files:
    if env_file and 'msgFlowWeb' in env_file:
        stdin, stdout, stderr = ssh.exec_command(f"grep '^DATABASE_URL=' {env_file}")
        result = stdout.read().decode('utf-8').strip()
        if result:
            db_url_line = result
            print(f"从 {env_file} 读取到 DATABASE_URL")
            break

if not db_url_line:
    print("ERROR: 未找到 DATABASE_URL，请手动配置")
    ssh.close()
    exit(1)

# 5. Create .env in msgflowtrading
print("\n5. 在 msgflowtrading 创建 .env:")
ssh.exec_command(f"echo '{db_url_line}' > /app/msgflowtrading/.env")[1].read()
print("✓ .env 已创建")

# 6. Update systemd service
print("\n6. 更新 systemd 服务配置:")
service_content = f"""[Unit]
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
print("✓ 服务配置已更新")

# 7. Restart service
print("\n7. 重启服务:")
ssh.exec_command("systemctl daemon-reload")[1].read()
ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
time.sleep(3)

# 8. Check service status
print("\n8. 服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl status msgflow-dynamic-worker --no-pager -n 0")
print(stdout.read().decode('utf-8'))

# 9. Check recent logs
print("\n9. 最新运行日志:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 20 --no-pager")
print(stdout.read().decode('utf-8'))

ssh.close()

print("\n✓ 修复完成！")
print("\n后续验证:")
print("  - 等待 2-3 分钟后检查是否有新消息被 OCR 处理")
print("  - 查看日志: ssh root@43.133.197.160 'journalctl -u msgflow-dynamic-worker -f'")
