#!/usr/bin/env python3
"""
检查消息 ingest 问题
"""
import os
import paramiko

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    print("="*80)
    print("🔍 检查消息 Ingest 问题")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)

        # 1. 检查最近是否有拉取到新消息
        print("\n1️⃣ 检查是否拉取到新消息（FETCHED）：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep '__FETCHED__\\|__PUSH_OK__\\|__INGEST' | tail -20"
        )
        print(stdout.read().decode('utf-8', errors='replace') or "❌ 未找到任何拉取/推送/ingest 标记")

        # 2. 检查 BATCH_SUMMARY
        print("\n2️⃣ 检查批次摘要：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep 'BATCH_SUMMARY' | tail -10"
        )
        print(stdout.read().decode('utf-8', errors='replace') or "❌ 未找到批次摘要")

        # 3. 检查任务日志文件
        print("\n3️⃣ 检查最近的任务日志：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "find /app/msgflowtrading/logs -name 'task_*.log' -mmin -10 -exec tail -50 {} \\; | grep -E 'FETCHED|PUSH|INGEST|msgflowweb' | head -30"
        )
        logs = stdout.read().decode('utf-8', errors='replace')
        print(logs or "❌ 任务日志中未找到拉取/推送记录")

        # 4. 检查数据库中最近的消息
        print("\n4️⃣ 检查数据库最近的消息：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("""
docker exec msgflow-postgres psql -U msgflow -d msgflow -c "
SELECT id, title, created_at, channel_id
FROM \"Message\"
ORDER BY created_at DESC
LIMIT 10;" 2>&1
""")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 5. 检查 msgflowtrading.py 是否正确运行
        print("\n5️⃣ 检查 msgflowtrading.py 调用：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep -A 5 'Running fetch' | tail -30"
        )
        print(stdout.read().decode('utf-8', errors='replace'))

        # 6. 手动运行一次看看输出
        print("\n6️⃣ 手动测试运行 msgflowtrading.py：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "cd /app/msgflowtrading && timeout 30 python3 msgflowtrading.py 2>&1 | head -100"
        )
        output = stdout.read().decode('utf-8', errors='replace')
        print(output)

        # 7. 检查 ingest 配置
        print("\n7️⃣ 检查 ingest 配置：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "grep -E 'msgflowweb_ingest_url|msgflowweb_ingest_token' /app/msgflowtrading/sync_config.json | head -5"
        )
        print(stdout.read().decode('utf-8', errors='replace'))

        ssh.close()

        print("\n" + "="*80)
        print("💡 问题分析")
        print("="*80)
        print("""
可能的原因：
1. 消息拉取功能失败（Lark API 问题）
2. 消息推送/ingest 失败（msgflowweb API 问题）
3. msgflowtrading.py 没有真正执行
4. 配置问题导致没有拉取到新消息
""")

    except Exception as e:
        print(f"❌ 错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
