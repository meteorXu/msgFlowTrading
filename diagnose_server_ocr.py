#!/usr/bin/env python3
"""Diagnose OCR issues on server."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【OCR 诊断】\n")

# 1. Check worker logs for OCR activity
print("1. Worker 最近 OCR 日志 (最近50行):")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 50 --no-pager | grep -i ocr")
output = stdout.read().decode('utf-8').strip()
print(output if output else "未找到 OCR 相关日志")

# 2. Check if OCR scripts exist
print("\n2. OCR 相关文件:")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && ls -la | grep -E 'ocr|image'")
print(stdout.read().decode('utf-8'))

# 3. Check Pillow installation
print("\n3. Pillow (图片处理库) 状态:")
stdin, stdout, stderr = ssh.exec_command("python3 -c 'from PIL import Image; print(\"Pillow OK\")'")
output = stdout.read().decode('utf-8').strip()
error = stderr.read().decode('utf-8').strip()
print(output if output else f"ERROR: {error}")

# 4. Check requests library
print("\n4. Requests (HTTP库) 状态:")
stdin, stdout, stderr = ssh.exec_command("python3 -c 'import requests; print(\"Requests OK\")'")
output = stdout.read().decode('utf-8').strip()
error = stderr.read().decode('utf-8').strip()
print(output if output else f"ERROR: {error}")

# 5. Check DATABASE_URL
print("\n5. DATABASE_URL 配置:")
stdin, stdout, stderr = ssh.exec_command("grep DATABASE_URL /root/msgFlowWeb/.env 2>&1 | head -1")
db_line = stdout.read().decode('utf-8').strip()
print(db_line[:80] + "..." if len(db_line) > 80 else db_line)

# 6. Check recent worker activity
print("\n6. Worker 最新运行日志 (最近30行):")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 30 --no-pager")
print(stdout.read().decode('utf-8'))

# 7. Check if msgflowtrading.py has OCR support
print("\n7. 检查 OCR 流程代码:")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && grep -n 'ocr_image_pipeline\\|compress' msgflowtrading.py | head -10")
print(stdout.read().decode('utf-8'))

# 8. Test OCR API endpoint directly
print("\n8. 测试 OCR API 可达性:")
stdin, stdout, stderr = ssh.exec_command("curl -s -o /dev/null -w '%{http_code}' https://msgflow.vip/api/admin/settings --max-time 5")
print(f"Settings API 状态码: {stdout.read().decode('utf-8')}")

ssh.close()
