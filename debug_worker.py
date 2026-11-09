#!/usr/bin/env python3
"""调试 worker 为什么不工作."""
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect("43.133.197.160", username="root", password=os.environ['MSG_SSH_PASSWORD'])

print("【Worker调试】\n")

# 1. 查看完整的 worker 日志
print("1. Worker完整日志（最近50行）:")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker -n 50 --no-pager")
print(stdout.read().decode('utf-8'))

# 2. 检查 worker 进程
print("\n2. Worker进程:")
stdin, stdout, stderr = ssh.exec_command("ps aux | grep msgflow_dynamic_worker | grep -v grep")
print(stdout.read().decode('utf-8'))

# 3. 检查环境变量
print("\n3. Worker环境变量:")
stdin, stdout, stderr = ssh.exec_command("systemctl show msgflow-dynamic-worker -p Environment --no-pager")
print(stdout.read().decode('utf-8'))

# 4. 手动运行一次看错误
print("\n4. 手动运行worker看错误:")
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && timeout 10 python3 msgflow_dynamic_worker.py 2>&1")
output = stdout.read().decode('utf-8')
error = stderr.read().decode('utf-8')
print(output)
if error:
    print("STDERR:", error)

ssh.close()
