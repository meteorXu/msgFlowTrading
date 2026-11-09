#!/usr/bin/env python3
"""
深入检查服务器端 OCR 日志，查找 10/16 07:09 的具体问题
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
    print("连接到服务器 43.133.197.160...")
    client = connect()

    try:
        print("\n" + "="*60)
        print("1. 查看 10/16 的 OCR consumer 日志文件")
        print("="*60)

        # 查看 10/16 的所有 OCR 日志
        output = exec_cmd(client,
            "cat /app/msgflowtrading/logs/ocr_queue_consumer_2026-10-16_*.log 2>/dev/null")
        if output.strip():
            print(output)
        else:
            print("没有找到 10/16 的 OCR 日志文件")

        print("\n" + "="*60)
        print("2. 查看 msgflow_worker.py 中壹霆频道的完整日志")
        print("="*60)

        # 查看壹霆频道在 07:00-07:20 的详细日志
        output = exec_cmd(client,
            'journalctl -u msgflow-dynamic-worker --since "2026-10-16 07:00" --until "2026-10-16 07:20" | '
            'grep -E "壹霆|cmqb1nnja000t9wil" | head -100')
        print(output)

        print("\n" + "="*60)
        print("3. 检查 OCR 队列和失败记录")
        print("="*60)

        # 查看壹霆频道的 OCR 失败记录
        output = exec_cmd(client,
            "cat /app/msgflowtrading/tmp_state/ocr_failed_outbox_cmqb1nnja000t9wilklpw15k4.json 2>/dev/null | "
            "python3 -m json.tool | head -50")
        if output.strip():
            print("壹霆频道的 OCR 失败记录:")
            print(output)
        else:
            print("没有找到壹霆频道的 OCR 失败记录")

        print("\n" + "="*60)
        print("4. 查看 ingest 日志中的壹霆频道")
        print("="*60)

        # 查看 ingest 相关的日志
        output = exec_cmd(client,
            'journalctl -u msgflow-dynamic-worker --since "2026-10-16 07:00" --until "2026-10-16 07:20" | '
            'grep -A 3 -B 3 "壹霆" | grep -E "(INGEST|msgflowweb|ingested|skip)"')
        if output.strip():
            print(output)
        else:
            print("没有找到 ingest 相关日志")

        print("\n" + "="*60)
        print("5. 检查当前 OCR consumer 状态")
        print("="*60)

        output = exec_cmd(client,
            "tail -50 /app/msgflowtrading/logs/ocr_queue_consumer_2026-10-16_01of03.log 2>/dev/null")
        if output.strip():
            print("最新的 OCR consumer 日志:")
            print(output[-1000:])  # 只显示最后1000字符

    finally:
        client.close()
        print("\n连接已关闭")

if __name__ == "__main__":
    sys.exit(main())
