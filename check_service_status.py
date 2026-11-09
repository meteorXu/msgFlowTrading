#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

print("=== 服务状态 ===")
stdin, stdout, stderr = ssh.exec_command('systemctl status msgflow-dynamic-worker --no-pager')
print(stdout.read().decode())

print("\n=== 最近日志 (最近10分钟) ===")
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | tail -100")
print(stdout.read().decode())

ssh.close()
