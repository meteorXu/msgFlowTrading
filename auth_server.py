#!/usr/bin/env python3
"""
在服务器上完成 lark-cli 授权（交互式）
"""

import os
import paramiko
import json

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

print("=== 步骤 1: 生成授权链接 ===")
stdin, stdout, stderr = ssh.exec_command(
    'lark-cli auth login --scope "im:message.group_msg:get_as_user im:message.p2p_msg:get_as_user im:message.reactions:read im:message:readonly" --no-wait --json'
)
output = stdout.read().decode('utf-8') + stderr.read().decode('utf-8')
print(output)

try:
    data = json.loads(output)
    verification_url = data['verification_url']
    device_code = data['device_code']

    print(f"\n=== 步骤 2: 扫码授权 ===")
    print(f"请用飞书 APP 扫描此链接:\n{verification_url}\n")

    # 生成二维码
    stdin, stdout, stderr = ssh.exec_command(
        f'lark-cli auth qrcode "{verification_url}" --output /tmp/qr.png'
    )
    stdout.channel.recv_exit_status()

    sftp = ssh.open_sftp()
    sftp.get('/tmp/qr.png', 'E:/msgflow/msgflowtrading/server_auth_qr.png')
    sftp.close()
    print(f"二维码已保存: E:/msgflow/msgflowtrading/server_auth_qr.png")

    input("\n扫码完成后按回车...")

    print("\n=== 步骤 3: 完成授权 ===")
    stdin, stdout, stderr = ssh.exec_command(f'lark-cli auth login --device-code "{device_code}"')
    print(stdout.read().decode('utf-8'))

    print("\n=== 验证 ===")
    stdin, stdout, stderr = ssh.exec_command('lark-cli doctor')
    print(stdout.read().decode('utf-8'))

except Exception as e:
    print(f"错误: {e}")

ssh.close()
