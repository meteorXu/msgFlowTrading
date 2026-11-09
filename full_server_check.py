#!/usr/bin/env python3
"""
全面检查服务端 trading 状态：
1. Trading 是否正常运行
2. 为什么没有 ingest 新消息
3. CI/CD git push → 自动部署是否正常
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
        print("\n" + "="*70)
        print("1. 检查 msgflow-dynamic-worker 服务状态")
        print("="*70)

        output = exec_cmd(client, "systemctl status msgflow-dynamic-worker --no-pager -l")
        print(output[:1500])

        print("\n" + "="*70)
        print("2. 检查最近的拉取活动（是否有新消息）")
        print("="*70)

        output = exec_cmd(client,
            'journalctl -u msgflow-dynamic-worker --since "30 minutes ago" | grep -E "(fetched=|ingested=|Running fetch)" | tail -20')
        if output.strip():
            print(output)
        else:
            print("❌ 最近 30 分钟没有拉取活动日志")

        print("\n" + "="*70)
        print("3. 检查配置读取（fetch_interval_seconds）")
        print("="*70)

        output = exec_cmd(client,
            'journalctl -u msgflow-dynamic-worker --since "10 minutes ago" | grep -i "interval" | tail -5')
        print(output if output.strip() else "没有找到间隔配置日志")

        print("\n" + "="*70)
        print("4. 检查 Git 版本和最新提交")
        print("="*70)

        output = exec_cmd(client, "cd /app/msgflowtrading && git log -1 --oneline")
        print(f"当前代码: {output.strip()}")

        output = exec_cmd(client, "cd /app/msgflowtrading && git status")
        print(f"工作区状态:\n{output}")

        print("\n" + "="*70)
        print("5. 检查 Webhook 服务（CI/CD 自动部署）")
        print("="*70)

        output = exec_cmd(client, "systemctl status msgflow-webhook --no-pager | head -20")
        print(output)

        output = exec_cmd(client, "curl -s http://localhost:5000/health")
        print(f"Webhook health: {output}")

        print("\n" + "="*70)
        print("6. 检查最近的部署日志")
        print("="*70)

        output = exec_cmd(client,
            'journalctl -u msgflow-webhook --since "1 hour ago" | grep -E "(deploy|git pull|restart)" | tail -10')
        if output.strip():
            print("最近的部署活动:")
            print(output)
        else:
            print("最近 1 小时没有部署活动")

        print("\n" + "="*70)
        print("7. 手动测试拉取消息")
        print("="*70)

        print("运行一次 msgflowtrading.py（测试是否能拉取消息）...")
        output = exec_cmd(client,
            "cd /app/msgflowtrading && timeout 30 python3 msgflowtrading.py 2>&1 | tail -50")
        print(output)

        print("\n" + "="*70)
        print("8. 检查 OCR consumer 状态")
        print("="*70)

        output = exec_cmd(client, "ps aux | grep ocr_queue_consumer | grep -v grep")
        if output.strip():
            lines = output.strip().split('\n')
            print(f"✓ {len(lines)} 个 OCR consumer 进程")
        else:
            print("❌ 没有 OCR consumer 进程")

        print("\n" + "="*70)
        print("诊断总结")
        print("="*70)

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
