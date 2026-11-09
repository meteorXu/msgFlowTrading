#!/usr/bin/env python3
"""
在服务器上设置 lark-cli 授权（调试版本）
"""

import os
import paramiko
import time

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    print("连接服务器...")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

    print("\n生成授权链接...")
    stdin, stdout, stderr = ssh.exec_command(
        'lark-cli auth login --scope "im:message.group_msg:get_as_user im:message.p2p_msg:get_as_user im:message.reactions:read im:message:readonly" --no-wait --json'
    )

    output = stdout.read().decode('utf-8')
    error = stderr.read().decode('utf-8')

    print("=== STDOUT ===")
    print(output)
    print("=== STDERR ===")
    print(error)
    print("=== END ===")

    # 如果 JSON 在 stderr 中
    json_output = output if output.strip() else error

    # 解析输出获取 verification_url 和 device_code
    import json
    try:
        data = json.loads(json_output)
        verification_url = data.get('verification_url')
        device_code = data.get('device_code')

        print(f"\n请用飞书 APP 扫描以下链接的二维码完成授权：")
        print(f"{verification_url}")
        print("\n生成二维码...")

        # 在服务器上生成二维码
        stdin, stdout, stderr = ssh.exec_command(
            f'lark-cli auth qrcode "{verification_url}" --output /tmp/lark_auth_qr.png'
        )
        stdout.channel.recv_exit_status()

        # 下载二维码到本地
        sftp = ssh.open_sftp()
        sftp.get('/tmp/lark_auth_qr.png', 'E:/msgflow/msgflowtrading/server_lark_auth_qr.png')
        sftp.close()

        print(f"二维码已保存到: E:/msgflow/msgflowtrading/server_lark_auth_qr.png")
        print("\n请用飞书 APP 扫码授权...")
        input("授权完成后按回车继续...")

        # 完成授权
        print("\n完成授权...")
        stdin, stdout, stderr = ssh.exec_command(
            f'lark-cli auth login --device-code "{device_code}"'
        )
        result_out = stdout.read().decode('utf-8')
        result_err = stderr.read().decode('utf-8')
        print("STDOUT:", result_out)
        print("STDERR:", result_err)

        # 验证
        print("\n验证授权...")
        stdin, stdout, stderr = ssh.exec_command('lark-cli doctor')
        print(stdout.read().decode('utf-8'))

    except Exception as e:
        print(f"错误: {e}")
        import traceback
        traceback.print_exc()

    ssh.close()

if __name__ == "__main__":
    main()
