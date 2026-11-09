#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

# 1. 上传修改后的 msgflow_dynamic_worker.py
with open('msgflow_dynamic_worker.py', 'r', encoding='utf-8') as f:
    content = f.read()
sftp = ssh.open_sftp()
with sftp.open('/app/msgflowtrading/msgflow_dynamic_worker.py', 'w') as f:
    f.write(content)
sftp.close()
print("✓ 已上传 msgflow_dynamic_worker.py")

# 2. 验证配置已恢复
stdin, stdout, stderr = ssh.exec_command("cd /app/msgflowtrading && python3 -c \"import json; c=json.load(open('sync_config.json')); print(f'{len(c[\\\"channels\\\"])} channels'); print('✓ cmv9mib4q00jt2dc2pnmpccow' if any(ch['id']=='cmv9mib4q00jt2dc2pnmpccow' for ch in c['channels']) else '✗ 未找到')\"")
print("配置:", stdout.read().decode())

# 3. 重启服务
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
print("✓ 已重启服务")

import time
time.sleep(3)

# 4. 验证服务状态
stdin, stdout, stderr = ssh.exec_command('systemctl is-active msgflow-dynamic-worker')
status = stdout.read().decode().strip()
print(f"服务状态: {status}")

# 5. 查看启动日志
stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 seconds ago' --no-pager | tail -15")
print("\n启动日志:")
print(stdout.read().decode())

ssh.close()
