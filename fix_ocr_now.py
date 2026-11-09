#!/usr/bin/env python3
"""
立即修复 OCR consumer 锁冲突 - 无需交互
"""
import os
import paramiko
import sys
import time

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
        print("\n=== 诊断 ===")
        print("检查 OCR consumer 进程...")
        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep | wc -l")
        print(f"当前运行: {output.strip()} 个进程")

        print("检查 lease 文件...")
        output = exec_cmd(client, "ls /app/msgflowtrading/tmp_state/*.lease.json 2>/dev/null | wc -l")
        print(f"Lease 文件: {output.strip()} 个")

        print("\n=== 执行修复 ===")

        # 1. 停止所有 OCR consumer
        print("\n[1/3] 停止所有 OCR consumer...")
        exec_cmd(client, "pkill -f ocr_queue_consumer")
        time.sleep(2)

        # 检查是否还有进程
        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep")
        if output.strip():
            print("强制结束残留进程...")
            exec_cmd(client, "pkill -9 -f ocr_queue_consumer")
            time.sleep(1)
        print("✓ 所有 OCR consumer 已停止")

        # 2. 清除 lease 文件
        print("\n[2/3] 清除 lease 文件...")
        exec_cmd(client, "rm -f /app/msgflowtrading/tmp_state/*.lease.json")
        output = exec_cmd(client, "ls /app/msgflowtrading/tmp_state/*.lease.json 2>&1")
        if "No such file" in output:
            print("✓ Lease 文件已清除")
        else:
            print(f"警告: 仍有文件 {output}")

        # 3. 重启服务
        print("\n[3/3] 重启 msgflow-dynamic-worker...")
        exec_cmd(client, "systemctl restart msgflow-dynamic-worker")
        time.sleep(5)

        print("\n=== 验证 ===")

        # 检查服务状态
        output = exec_cmd(client, "systemctl is-active msgflow-dynamic-worker")
        print(f"服务状态: {output.strip()}")

        # 检查新的 OCR consumer 进程
        time.sleep(3)
        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep")
        if output.strip():
            lines = output.strip().split('\n')
            print(f"\n✓ OCR consumers 已启动 ({len(lines)} 个进程)")
            for line in lines:
                parts = line.split()
                print(f"  PID {parts[1]}")
        else:
            print("\n✗ 警告: 没有 OCR consumer 进程")
            return 1

        # 等待并检查日志
        print("\n等待 OCR consumer 初始化...")
        time.sleep(5)

        output = exec_cmd(client,
            "tail -30 /app/msgflowtrading/logs/ocr_queue_consumer_$(date +%Y-%m-%d)_01of03.log 2>/dev/null | tail -10")
        if output.strip():
            print("\n最新日志:")
            print(output)

            # 检查是否仍有 "another shard instance" 错误
            if "another shard instance" in output:
                print("\n✗ 警告: 锁冲突仍然存在")
                return 1
            elif "started lock_id" in output:
                print("\n✓ OCR consumer 成功启动并获取锁")
            else:
                print("\n日志已生成，等待处理任务...")
        else:
            print("\n日志文件尚未生成（正常，刚启动）")

        print("\n=== 修复完成 ===")
        print("\n后续监控:")
        print("1. 查看实时日志: tail -f /app/msgflowtrading/logs/ocr_queue_consumer_*_01of03.log")
        print("2. 检查服务状态: systemctl status msgflow-dynamic-worker")
        print("3. 等待几分钟后检查是否有 OCR 处理活动")

        return 0

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
