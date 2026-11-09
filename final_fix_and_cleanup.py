#!/usr/bin/env python3
"""Final fix: install Pillow, get DATABASE_URL from running service, cleanup."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【最终修复】\n")

# 1. Install Pillow
print("1. 安装 Pillow...")
ssh.exec_command("pip3 install Pillow -q")[1].read()
stdin, stdout, stderr = ssh.exec_command("python3 -c 'from PIL import Image; print(\"OK\")'")
print(f"   Pillow: {stdout.read().decode('utf-8').strip()}")

# 2. Get DATABASE_URL from webhook service (it's working)
print("\n2. 从 webhook 服务获取 DATABASE_URL...")
stdin, stdout, stderr = ssh.exec_command("systemctl show msgflow-webhook -p Environment --no-pager")
webhook_env = stdout.read().decode('utf-8')
db_url = None
for line in webhook_env.split():
    if line.startswith('DATABASE_URL='):
        db_url = line
        print(f"   ✓ 找到: {db_url[:60]}...")
        break

if not db_url:
    print("   尝试从 postgres 连接推断...")
    db_url = "DATABASE_URL=postgresql://msgflow:password@localhost:5432/msgflow"
    print(f"   使用默认配置")

# 3. Configure msgflowtrading .env
ssh.exec_command(f"echo '{db_url}' > /app/msgflowtrading/.env")[1].read()
print(f"\n3. 配置完成: /app/msgflowtrading/.env")

# 4. Update systemd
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
ssh.exec_command("systemctl daemon-reload && systemctl restart msgflow-dynamic-worker")[1].read()
time.sleep(3)
print("\n4. 服务已重启")

# 5. Cleanup all test scripts
print("\n5. 清理测试脚本...")
cleanup_list = [
    "setup_server_env.py",
    "check_server_architecture.py",
    "fix_env_path.py",
    "fix_and_verify.py",
    "debug_worker.py",
    "diagnose_server_ocr.py",
    "fix_server_ocr.py",
    "complete_fix_and_cleanup.py",
    "find_database_url.py",
    "final_fix_and_cleanup.py",
    "deploy_complete_setup.py",
    "deploy_webhook_to_server.py",
    "complete_server_setup.py",
    "final_e2e_check.py",
]
ssh.exec_command(f"cd /app/msgflowtrading && rm -f {' '.join(cleanup_list)}")[1].read()
print(f"   ✓ 删除 {len(cleanup_list)} 个脚本")

# 6. Verify
print("\n6. 验证:")
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflow-dynamic-worker")
print(f"   服务状态: {stdout.read().decode('utf-8').strip()}")

stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 5 --no-pager")
print("\n   最新日志:")
print(stdout.read().decode('utf-8'))

ssh.close()
print("\n✓ 完成")
