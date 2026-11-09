#!/usr/bin/env python3
"""
从本地复制完整 lark-cli 配置到服务器
"""

import paramiko
import os
from pathlib import Path

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)
    sftp = ssh.open_sftp()

    print("复制 lark-cli 配置到服务器...")

    local_lark_dir = Path.home() / ".lark-cli"

    # 确保服务器目录存在
    ssh.exec_command("mkdir -p /root/.lark-cli")

    # 复制所有配置文件
    for file in local_lark_dir.glob("*"):
        if file.is_file():
            remote_path = f"/root/.lark-cli/{file.name}"
            print(f"上传 {file.name}...")
            sftp.put(str(file), remote_path)

    # 验证
    print("\n验证配置...")
    stdin, stdout, stderr = ssh.exec_command("lark-cli doctor")
    print(stdout.read().decode('utf-8'))

    sftp.close()
    ssh.close()
    print("\n✅ 配置已同步")

if __name__ == "__main__":
    main()
