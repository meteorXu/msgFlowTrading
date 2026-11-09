#!/usr/bin/env python3
"""
检查 worker 结构和 OCR consumer 启动逻辑
"""
import os
import paramiko
import sys

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASS = os.environ['MSG_SSH_PASSWORD']

def connect():
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(hostname=SERVER_HOST, username=SERVER_USER, password=SERVER_PASS, timeout=10)
    return client

def exec_cmd(client, cmd):
    stdin, stdout, stderr = client.exec_command(cmd)
    stdout.channel.recv_exit_status()
    return stdout.read().decode('utf-8', errors='replace')

def main():
    print("连接服务器...")
    client = connect()

    try:
        print("\n=== 1. 查看 msgflow_dynamic_worker.py 是否存在 ===")
        output = exec_cmd(client, "ls -la /app/msgflowtrading/msgflow_dynamic_worker.py")
        print(output)

        print("\n=== 2. 查看 msgflow_dynamic_worker.py 内容 ===")
        output = exec_cmd(client, "cat /app/msgflowtrading/msgflow_dynamic_worker.py | head -50")
        print(output)

        print("\n=== 3. 查看 msgflowtrading.py 中的 ensure_ocr_queue_consumers ===")
        output = exec_cmd(client,
            "grep -A 30 'def ensure_ocr_queue_consumers' /app/msgflowtrading/msgflowtrading.py")
        print(output)

        print("\n=== 4. 检查 msgflowtrading.py 何时调用 ensure_ocr_queue_consumers ===")
        output = exec_cmd(client,
            "grep -n 'ensure_ocr_queue_consumers' /app/msgflowtrading/msgflowtrading.py")
        print(output)

        print("\n=== 解决方案 ===")
        print("服务器上应该只有一个服务负责启动 OCR consumers")
        print("需要确认:")
        print("1. msgflow-dynamic-worker.py 是否应该启动 OCR consumers")
        print("2. msgflowtrading.py 是否应该停止启动 OCR consumers")

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
