#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

print("=== 检查备份 ===")
stdin, stdout, stderr = ssh.exec_command('ls -lh /app/msgflowtrading/sync_config.json')
opt_exists = not stderr.read().decode()
if opt_exists:
    print(stdout.read().decode())

print("\n=== 恢复配置 ===")
if opt_exists:
    stdin, stdout, stderr = ssh.exec_command('cp /app/msgflowtrading/sync_config.json /app/msgflowtrading/sync_config.json')
    stdout.read()

    stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && python3 -c \"import json; c=json.load(open('sync_config.json')); print(f'{len(c[\\\"channels\\\"])} channels restored')\"")
    print(stdout.read().decode())
else:
    print("⚠ /opt 下也没有备份")

print("\n=== 重启服务 ===")
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
print("✓ 服务已重启")

ssh.close()
