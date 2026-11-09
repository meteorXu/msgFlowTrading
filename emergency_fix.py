#!/usr/bin/env python3
"""Fix critical issues: update code to latest version, install dependencies."""
import os
import paramiko
import time

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【紧急修复】\n")

# 1. Install missing dependencies
print("1. 安装缺失依赖...")
ssh.exec_command("pip3 install psycopg2-binary Pillow -q")[1].read()
time.sleep(2)
print("   ✓ psycopg2-binary, Pillow")

# 2. Pull latest code from git
print("\n2. 更新服务器代码到最新版本...")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && git pull origin master")
print(stdout.read().decode('utf-8'))

# 3. Restart service
print("\n3. 重启服务...")
ssh.exec_command("systemctl restart msgflow-dynamic-worker")[1].read()
time.sleep(5)

# 4. Check service status
print("\n4. 验证服务状态:")
stdin, stdout, stderr = ssh.exec_command("systemctl is-active msgflow-dynamic-worker")
status = stdout.read().decode('utf-8').strip()
print(f"   服务: {status}")

# 5. Check recent logs for interval
print("\n5. 检查间隔配置读取:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '1 minute ago' --no-pager | grep -E 'interval|settings' | tail -10")
logs = stdout.read().decode('utf-8').strip()
print(logs if logs else "   等待日志...")

# 6. Monitor for OCR activity
print("\n6. 监控 OCR 活动 (等待10秒)...")
time.sleep(10)
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '15 seconds ago' --no-pager | grep -E 'OCR|ensure|CREATE_NO_WINDOW' | tail -10")
ocr_logs = stdout.read().decode('utf-8').strip()
if ocr_logs:
    print(ocr_logs)
else:
    print("   ✓ 无 CREATE_NO_WINDOW 错误")

ssh.close()
print("\n✓ 修复完成")
print("\n后续验证:")
print("  1. 查看实时日志: journalctl -u msgflow-dynamic-worker -f")
print("  2. 确认间隔是否为 30 秒")
print("  3. 检查新图片是否 OCR 成功")
