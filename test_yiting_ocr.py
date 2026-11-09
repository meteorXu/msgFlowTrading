#!/usr/bin/env python3
import os
import paramiko

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect('43.133.197.160', username='root', password=os.environ['MSG_SSH_PASSWORD'])

# 读取本地文件
with open('ocr_image_pipeline.py', 'r', encoding='utf-8') as f:
    content = f.read()

# 上传
sftp = ssh.open_sftp()
with sftp.open('/app/msgflowtrading/ocr_image_pipeline.py', 'w') as f:
    f.write(content)
sftp.close()

print("✓ 已上传 ocr_image_pipeline.py")

# 重启服务
stdin, stdout, stderr = ssh.exec_command('systemctl restart msgflow-dynamic-worker')
stdout.read()
print("✓ 已重启服务")

# 手动拉取消息测试
print("\n手动拉取壹霆频道消息...")
stdin, stdout, stderr = ssh.exec_command('cd /app/msgflowtrading && timeout 60 python3 msgflowtrading.py 2>&1')
output = stdout.read().decode()
print(output[:3000])

ssh.close()
