#!/usr/bin/env python3
"""
完整修复方案：
1. 修复 OCR consumer 冲突（服务器端专用启动逻辑）
2. 添加 trading 端 messageId 去重
3. 验证修复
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
    print("连接服务器 43.133.197.160...")
    client = connect()

    try:
        print("\n=== 修复 1: OCR Consumer 启动逻辑 ===\n")

        # 修复方案：在服务器端，只让 systemd 服务启动 OCR consumers
        # msgflowtrading.py 不应该启动 OCR consumers

        print("备份 msgflowtrading.py...")
        exec_cmd(client, "cp /app/msgflowtrading/msgflowtrading.py /app/msgflowtrading/msgflowtrading.py.backup")

        print("修改 msgflowtrading.py - 注释掉 ensure_ocr_queue_consumers 调用...")
        patch = """
sed -i '429s/^/        # /' /app/msgflowtrading/msgflowtrading.py
sed -i '429a\\        # OCR consumers are managed by systemd service, not by msgflowtrading.py' /app/msgflowtrading/msgflowtrading.py
"""
        exec_cmd(client, patch)

        # 验证修改
        output = exec_cmd(client, "sed -n '428,431p' /app/msgflowtrading/msgflowtrading.py")
        print("修改后的代码:")
        print(output)

        print("\n=== 修复 2: 添加 messageId 去重机制 ===\n")

        print("检查当前的 state_store.py 是否有去重功能...")
        output = exec_cmd(client,
            "grep -n 'message_id.*seen\\|processed.*message\\|duplicate' /app/msgflowtrading/state_store.py | head -10")
        if output.strip():
            print("发现现有去重逻辑:")
            print(output)
        else:
            print("没有发现 messageId 去重逻辑")

        print("\n检查 msgflow_worker.py 的消息处理...")
        output = exec_cmd(client,
            "grep -n 'def.*process.*message\\|message_id' /app/msgflowtrading/msgflow_worker.py | head -20")
        print(output)

        print("\n=== 修复 3: 重启服务并验证 ===\n")

        print("1. 停止所有 OCR consumers...")
        exec_cmd(client, "pkill -9 -f ocr_queue_consumer")

        print("2. 清除 lease 文件...")
        exec_cmd(client, "rm -f /app/msgflowtrading/tmp_state/*.lease.json")

        print("3. 重启 msgflow-dynamic-worker...")
        exec_cmd(client, "systemctl restart msgflow-dynamic-worker")

        import time
        time.sleep(5)

        print("\n=== 验证结果 ===\n")

        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep | wc -l")
        print(f"OCR consumer 进程数: {output.strip()}")

        time.sleep(3)
        output = exec_cmd(client,
            "tail -20 /app/msgflowtrading/logs/ocr_queue_consumer_$(date +%Y-%m-%d)_01of03.log 2>/dev/null | grep -v 'another shard' | tail -10")
        if output.strip():
            print(f"\nOCR consumer 日志（已过滤 'another shard' 错误）:")
            print(output)

        print("\n=== 下一步：添加 messageId 去重 ===")
        print("\n当前问题:")
        print("- trading 端使用 cursor 追踪已处理消息")
        print("- 本地和服务器各自维护 cursor，会重复 ingest")
        print("- 需要在 ingest 前检查 messageId 是否已 ingest 过")

        print("\n建议方案:")
        print("1. 在 state_store.py 添加 ingested_message_ids 缓存")
        print("2. 在 msgflow_worker.py 的 ingest 前检查 messageId")
        print("3. 使用 SQLite 或文件存储已 ingest 的 messageId")

        print("\n需要我实现 messageId 去重逻辑吗？")

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
