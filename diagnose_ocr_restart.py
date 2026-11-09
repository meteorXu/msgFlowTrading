#!/usr/bin/env python3
"""
深入诊断：找出是什么在不断启动 OCR consumer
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
        print("\n=== 1. 检查 msgflow-dynamic-worker 服务配置 ===")
        output = exec_cmd(client, "systemctl cat msgflow-dynamic-worker | head -30")
        print(output)

        print("\n=== 2. 检查 cron 是否在启动 OCR consumer ===")
        output = exec_cmd(client, "crontab -l | grep -i ocr")
        print(output if output.strip() else "Cron 中没有 OCR 相关任务")

        print("\n=== 3. 检查 msgflowtrading.py 是否会启动 OCR consumer ===")
        output = exec_cmd(client,
            "grep -n 'ocr_queue_consumer\\|subprocess.*ocr' /app/msgflowtrading/msgflowtrading.py | head -10")
        print(output if output.strip() else "msgflowtrading.py 不启动 OCR consumer")

        print("\n=== 4. 查看最近 1 分钟内启动 OCR consumer 的记录 ===")
        output = exec_cmd(client,
            "journalctl --since '1 minute ago' | grep 'ocr_queue_consumer' | tail -20")
        print(output if output.strip() else "最近 1 分钟没有启动记录")

        print("\n=== 5. 检查当前正在运行的 OCR consumer 父进程 ===")
        output = exec_cmd(client,
            "ps -ef | grep ocr_queue_consumer | grep -v grep")
        print(output)

        print("\n=== 6. 检查 msgflow_dynamic_worker.py ===")
        output = exec_cmd(client,
            "grep -A 10 'ocr_queue_consumer' /app/msgflowtrading/msgflow_dynamic_worker.py 2>/dev/null | head -20")
        if output.strip():
            print("找到 msgflow_dynamic_worker.py 中的 OCR consumer 启动逻辑:")
            print(output)
        else:
            print("msgflow_dynamic_worker.py 不存在或不包含 OCR consumer")

        print("\n=== 诊断结论 ===")
        print("需要找到谁在不断启动新的 OCR consumer 实例")
        print("可能的原因:")
        print("1. msgflow-dynamic-worker 服务定期重启 OCR consumers")
        print("2. msgflowtrading.py 每次运行都启动新的 OCR consumers")
        print("3. 某个 cron 任务在定期启动")

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
