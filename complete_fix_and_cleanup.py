#!/usr/bin/env python3
"""Complete fix: install Pillow, configure DATABASE_URL, cleanup test scripts."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【完整修复与清理】\n")

# 1. Install Pillow
print("1. 安装 Pillow...")
stdin, stdout, stderr = ssh.exec_command("pip3 install Pillow 2>&1")
stdout.read()

stdin, stdout, stderr = ssh.exec_command("python3 -c 'from PIL import Image; print(\"OK\")'")
result = stdout.read().decode('utf-8').strip()
print(f"   Pillow: {result}")

# 2. Find DATABASE_URL from msgFlowWeb deployment
print("\n2. 查找 DATABASE_URL...")
stdin, stdout, stderr = ssh.exec_command("find /root -name '.env*' 2>/dev/null | head -10")
env_files = [f.strip() for f in stdout.read().decode('utf-8').split('\n') if f.strip()]
print(f"   找到 {len(env_files)} 个环境文件")

db_url = None
for env_file in env_files:
    stdin, stdout, stderr = ssh.exec_command(f"grep '^DATABASE_URL=' '{env_file}' 2>/dev/null")
    line = stdout.read().decode('utf-8').strip()
    if line and '=' in line and len(line) > 20:
        db_url = line
        print(f"   ✓ 从 {env_file} 读取到 DATABASE_URL")
        break

if not db_url:
    print("\n   ✗ 未找到有效的 DATABASE_URL")
    print("   提示: 请确认 msgFlowWeb 已部署到服务器并配置了 .env 文件")
    print("   或者手动提供 DATABASE_URL")
    ssh.close()
    exit(1)

# 3. Configure msgflowtrading .env
print("\n3. 配置 msgflowtrading/.env...")
ssh.exec_command(f"echo '{db_url}' > /app/msgflowtrading/.env")[1].read()
print("   ✓ .env 已创建")

# 4. Update systemd service
print("\n4. 更新 systemd 服务...")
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
print("   ✓ 服务已重启")
time.sleep(3)

# 5. Cleanup test/debug scripts
print("\n5. 清理测试脚本...")
cleanup_scripts = [
    "setup_server_env.py",
    "check_server_architecture.py",
    "fix_env_path.py",
    "fix_and_verify.py",
    "debug_worker.py",
    "diagnose_server_ocr.py",
    "fix_server_ocr.py",
    "deploy_complete_setup.py",
    "deploy_webhook_to_server.py",
    "complete_server_setup.py",
    "final_e2e_check.py",
]

for script in cleanup_scripts:
    ssh.exec_command(f"rm -f /app/msgflowtrading/{script}")[1].read()

print(f"   ✓ 已删除 {len(cleanup_scripts)} 个测试脚本")

# 6. Verify service status
print("\n6. 验证服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflow-dynamic-worker")
status = stdout.read().decode('utf-8').strip()
print(f"   状态: {status}")

# 7. Check recent logs
print("\n7. 最新日志 (最近10行):")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 10 --no-pager")
print(stdout.read().decode('utf-8'))

ssh.close()

print("\n✓ 修复完成！")
print("\n后续步骤:")
print("  1. 等待 2-3 分钟后查看 https://msgflow.vip/zhibojian?channelId=xxx")
print("  2. 确认新图片是否正常 OCR")
print("  3. 查看实时日志: journalctl -u msgflow-dynamic-worker -f")
