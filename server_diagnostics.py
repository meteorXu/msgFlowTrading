#!/usr/bin/env python3
"""
使用 paramiko 连接服务器执行三个关键任务：
1. 部署 channel 自动同步 crontab
2. 诊断 OCR 失败原因
3. 验证 ingest 去重机制
"""
import os
import paramiko
import sys
import time
from pathlib import Path

SERVER_HOST = "msgflow.vip"
SERVER_USER = "root"
SERVER_PASS = os.environ['MSG_SSH_PASSWORD']
SERVER_TRADING_PATH = "/app/msgflowtrading"

def connect_ssh():
    """建立 SSH 连接"""
    print(f"[SSH] Connecting to {SERVER_USER}@{SERVER_HOST}...")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    try:
        client.connect(
            hostname=SERVER_HOST,
            username=SERVER_USER,
            password=SERVER_PASS,
            timeout=10
        )
        print("[SSH] ✓ Connected")
        return client
    except Exception as e:
        print(f"[SSH] ✗ Connection failed: {e}")
        return None

def exec_command(client, command, description=""):
    """执行命令并返回结果"""
    if description:
        print(f"\n[EXEC] {description}")
    print(f"[CMD] {command}")

    stdin, stdout, stderr = client.exec_command(command)
    exit_code = stdout.channel.recv_exit_status()

    output = stdout.read().decode('utf-8', errors='replace')
    error = stderr.read().decode('utf-8', errors='replace')

    if output:
        print(output)
    if error and exit_code != 0:
        print(f"[ERROR] {error}")

    return exit_code, output, error

def task1_setup_crontab(client):
    """任务1: 部署 channel 自动同步"""
    print("\n" + "="*60)
    print("TASK 1: 部署 channel 自动同步 crontab")
    print("="*60)

    # 检查 sync_channels_from_web.py 是否存在
    code, output, _ = exec_command(
        client,
        f"ls -la {SERVER_TRADING_PATH}/sync_channels_from_web.py",
        "检查同步脚本"
    )

    if code != 0:
        print("[WARN] sync_channels_from_web.py 不存在，需要先部署")
        return False

    # 检查现有 crontab
    exec_command(client, "crontab -l", "查看现有 crontab")

    # 添加 crontab 任务
    cron_entry = f"0 * * * * cd {SERVER_TRADING_PATH} && /usr/bin/python3 sync_channels_from_web.py >> /var/log/msgflow-sync.log 2>&1"

    # 获取现有 crontab，添加新任务
    code, current_cron, _ = client.exec_command("crontab -l 2>/dev/null")
    current_cron = current_cron.read().decode('utf-8', errors='replace')

    # 检查是否已存在
    if "sync_channels_from_web.py" in current_cron:
        print("[INFO] Crontab 任务已存在，跳过添加")
        return True

    # 添加新任务
    new_cron = current_cron.rstrip() + f"\n{cron_entry}\n"

    stdin, stdout, stderr = client.exec_command("crontab -")
    stdin.write(new_cron)
    stdin.channel.shutdown_write()

    exit_code = stdout.channel.recv_exit_status()
    if exit_code == 0:
        print("[SUCCESS] ✓ Crontab 任务已添加")
        exec_command(client, "crontab -l", "验证 crontab")
        return True
    else:
        print(f"[ERROR] ✗ 添加 crontab 失败: {stderr.read().decode()}")
        return False

def task2_diagnose_ocr(client):
    """任务2: 诊断 10/16 07:09 OCR 失败"""
    print("\n" + "="*60)
    print("TASK 2: 诊断 OCR 失败 (壹霆 channel, 10/16 07:09)")
    print("="*60)

    # 检查 OCR consumer 进程
    exec_command(
        client,
        "ps aux | grep ocr_queue_consumer | grep -v grep",
        "检查 OCR consumer 进程"
    )

    # 查看 OCR consumer 日志
    exec_command(
        client,
        f"ls -lt {SERVER_TRADING_PATH}/logs/ocr_queue_consumer*.log 2>/dev/null | head -5",
        "列出 OCR 日志文件"
    )

    # 查看 10/16 07:00-07:20 的日志
    exec_command(
        client,
        'journalctl -u msgflow-dynamic-worker --since "2026-10-16 07:00" --until "2026-10-16 07:20" | grep -E "(壹霆|cmqb1nnja000t9wilklpw15k4|OCR|image)" | head -50',
        "查看壹霆频道 OCR 相关日志"
    )

    # 查看最近的 OCR 失败记录
    exec_command(
        client,
        f"tail -100 {SERVER_TRADING_PATH}/logs/ocr_queue_consumer_01of03.log 2>/dev/null | grep -E '(failed|error|ERROR|Failed)' -i | tail -20",
        "查看 OCR consumer 错误日志"
    )

    # 检查 OCR queue 状态
    exec_command(
        client,
        f"ls -la {SERVER_TRADING_PATH}/tmp_state/*ocr* 2>/dev/null | head -10",
        "检查 OCR 队列文件"
    )

    return True

def task3_verify_deduplication(client):
    """任务3: 验证 ingest 去重机制"""
    print("\n" + "="*60)
    print("TASK 3: 验证 ingest DB 去重机制")
    print("="*60)

    # 查看最近的 ingest 日志
    exec_command(
        client,
        'journalctl -u msgflow-dynamic-worker -n 100 | grep -E "(BATCH_SUMMARY|ingest|skipCount)" | tail -30',
        "查看最近的 ingest 统计"
    )

    # 检查 msgflowtrading.py 中的去重逻辑
    exec_command(
        client,
        f"grep -n 'skipCount\\|skip_count\\|duplicate' {SERVER_TRADING_PATH}/msgflowtrading.py | head -10",
        "检查 trading 脚本中的去重相关代码"
    )

    # 查看最近一次完整的 batch 结果
    exec_command(
        client,
        'journalctl -u msgflow-dynamic-worker --since "30 minutes ago" | grep "BATCH_SUMMARY" | tail -5',
        "查看最近 30 分钟的批次摘要"
    )

    return True

def verify_sync_config(client):
    """验证 sync_config.json 配置"""
    print("\n" + "="*60)
    print("验证 sync_config.json 配置")
    print("="*60)

    # 检查配置文件
    exec_command(
        client,
        f"ls -lh {SERVER_TRADING_PATH}/sync_config.json",
        "检查配置文件"
    )

    # 查看任务数量
    exec_command(
        client,
        f"cat {SERVER_TRADING_PATH}/sync_config.json | python3 -c 'import sys, json; cfg=json.load(sys.stdin); print(f\"Tasks: {{len(cfg.get(\\'tasks\\', []))}}\"); print(f\"OCR consumers: {{cfg.get(\\'ocr_queue_consumer_count\\', 0)}}\"); print(f\"Ingest URL: {{cfg.get(\\'msgflowweb_ingest_url\\', \\'N/A\\')}}\")' 2>/dev/null",
        "查看配置摘要"
    )

    # 测试从 Web 同步
    exec_command(
        client,
        f"cd {SERVER_TRADING_PATH} && /usr/bin/python3 sync_channels_from_web.py",
        "测试从 Web 同步频道配置"
    )

    return True

def main():
    client = connect_ssh()
    if not client:
        return 1

    try:
        # 任务1: 部署 crontab
        success1 = task1_setup_crontab(client)

        # 任务2: 诊断 OCR
        success2 = task2_diagnose_ocr(client)

        # 任务3: 验证去重
        success3 = task3_verify_deduplication(client)

        # 验证配置
        verify_sync_config(client)

        print("\n" + "="*60)
        print("执行总结")
        print("="*60)
        print(f"任务1 (部署 crontab): {'✓ 成功' if success1 else '✗ 失败'}")
        print(f"任务2 (诊断 OCR): {'✓ 完成' if success2 else '✗ 失败'}")
        print(f"任务3 (验证去重): {'✓ 完成' if success3 else '✗ 失败'}")

        return 0 if (success1 and success2 and success3) else 1

    finally:
        client.close()
        print("\n[SSH] Connection closed")

if __name__ == "__main__":
    sys.exit(main())
