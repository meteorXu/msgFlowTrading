#!/usr/bin/env python3
"""
诊断并修复 OCR consumer 锁冲突问题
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
        print("\n=== 1. 检查 OCR consumer 进程状态 ===")
        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep")
        print(output)

        print("\n=== 2. 检查 lease 文件 ===")
        output = exec_cmd(client, "ls -lah /app/msgflowtrading/tmp_state/*.lease.json 2>/dev/null")
        print(output if output.strip() else "没有 lease 文件")

        print("\n=== 3. 查看 lease 文件内容 ===")
        output = exec_cmd(client, "cat /app/msgflowtrading/tmp_state/ocr_queue_consumer*.lease.json 2>/dev/null")
        if output.strip():
            print(output)
        else:
            print("lease 文件为空或不存在")

        print("\n=== 4. 检查 ocr_queue_consumer.py 的锁机制 ===")
        output = exec_cmd(client, "grep -n 'another shard instance\\|lease\\|lock' /app/msgflowtrading/ocr_queue_consumer.py | head -30")
        print(output)

        print("\n=== 诊断结论 ===")
        print("OCR consumers 不断退出，原因是它们检测到其他实例在运行")
        print("但实际上没有实例在处理任务\n")

        print("=== 修复方案 ===")
        print("1. 停止所有 OCR consumer 进程")
        print("2. 清除所有 lease 文件")
        print("3. 重启 msgflow-dynamic-worker 服务\n")

        answer = input("是否执行修复? (yes/no): ")
        if answer.lower() != 'yes':
            print("取消修复")
            return 1

        print("\n=== 执行修复 ===")

        # 1. 停止所有 OCR consumer
        print("\n[1/3] 停止所有 OCR consumer 进程...")
        output = exec_cmd(client, "pkill -f ocr_queue_consumer")
        print("已发送停止信号")

        # 等待进程退出
        import time
        time.sleep(2)

        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep")
        if output.strip():
            print(f"警告: 仍有进程运行:\n{output}")
            print("强制结束...")
            exec_cmd(client, "pkill -9 -f ocr_queue_consumer")
            time.sleep(1)
        else:
            print("✓ 所有进程已停止")

        # 2. 清除 lease 文件
        print("\n[2/3] 清除 lease 文件...")
        output = exec_cmd(client, "rm -f /app/msgflowtrading/tmp_state/*.lease.json")
        output = exec_cmd(client, "ls /app/msgflowtrading/tmp_state/*.lease.json 2>&1")
        if "No such file" in output:
            print("✓ lease 文件已清除")
        else:
            print(f"仍有文件:\n{output}")

        # 3. 重启服务
        print("\n[3/3] 重启 msgflow-dynamic-worker 服务...")
        output = exec_cmd(client, "systemctl restart msgflow-dynamic-worker")
        time.sleep(3)

        # 验证
        print("\n=== 验证修复结果 ===")

        print("\n检查 msgflow-dynamic-worker 状态:")
        output = exec_cmd(client, "systemctl status msgflow-dynamic-worker | head -15")
        print(output)

        print("\n检查 OCR consumer 进程:")
        time.sleep(2)
        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep")
        if output.strip():
            lines = output.strip().split('\n')
            print(f"✓ 发现 {len(lines)} 个 OCR consumer 进程:")
            print(output)
        else:
            print("✗ 没有 OCR consumer 进程运行")

        print("\n检查最新的 OCR 日志:")
        time.sleep(3)
        output = exec_cmd(client,
            "tail -20 /app/msgflowtrading/logs/ocr_queue_consumer_$(date +%Y-%m-%d)_01of03.log 2>/dev/null")
        print(output if output.strip() else "日志文件尚未生成")

        print("\n=== 修复完成 ===")
        print("\n后续验证:")
        print("1. 等待几分钟后检查是否有新的 OCR 处理")
        print("2. 查看日志: tail -f /app/msgflowtrading/logs/ocr_queue_consumer_*_01of03.log")
        print("3. 检查 journalctl: journalctl -u msgflow-dynamic-worker -f")

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
