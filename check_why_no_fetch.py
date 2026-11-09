#!/usr/bin/env python3
"""
深入检查为什么没有拉取到消息
"""
import os
import paramiko

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    print("="*80)
    print("🔍 检查为什么 fetched=0")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)

        # 1. 查看具体某个任务的详细日志
        print("\n1️⃣ 查看任务1（花月痕）的详细日志：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "find /app/msgflowtrading/logs -name 'task_1_*.log' -mmin -5 -exec tail -100 {} \\; | tail -100"
        )
        print(stdout.read().decode('utf-8', errors='replace'))

        # 2. 检查 init_time 是否太新
        print("\n2️⃣ 检查 sync_config.json 中的 init_time：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "grep -A 5 '花月痕' /app/msgflowtrading/sync_config.json | head -10"
        )
        print(stdout.read().decode('utf-8', errors='replace'))

        # 3. 检查 cursor 文件
        print("\n3️⃣ 检查 cursor 状态：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "ls -lh /app/msgflowtrading/tmp_state/*.cursor.json | head -10"
        )
        print(stdout.read().decode('utf-8', errors='replace'))

        stdin, stdout, stderr = ssh.exec_command(
            "cat /app/msgflowtrading/tmp_state/task_1.cursor.json 2>&1 | head -20"
        )
        print("Task 1 cursor 内容：")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 4. 手动测试单个任务
        print("\n4️⃣ 手动测试单个任务（显示详细输出）：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("""
cd /app/msgflowtrading
python3 << 'EOF'
import json
import sys
sys.path.insert(0, '/app/msgflowtrading')

# 读取配置
with open('sync_config.json', 'r', encoding='utf-8') as f:
    config = json.load(f)

# 取第一个任务
task = config['tasks'][0]
print(f"任务名称: {task['group_name']}")
print(f"Chat IDs: {task['chat_ids']}")
print(f"Init time: {task['init_time']}")
print(f"Enabled: {task.get('enable', True)}")

# 检查 cursor
import os
cursor_file = f"/app/msgflowtrading/tmp_state/task_1.cursor.json"
if os.path.exists(cursor_file):
    with open(cursor_file) as f:
        cursor = json.load(f)
    print(f"Cursor exists: {cursor.get('cursor_time', 'N/A')}")
else:
    print("No cursor file")
EOF
""")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 5. 检查 Lark 认证
        print("\n5️⃣ 检查 Lark 认证配置：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "grep -E 'FEISHU_APP_ID|FEISHU_APP_SECRET|LARK_APP_ID|LARK_APP_SECRET' /app/msgflowtrading/.env | head -5"
        )
        env_config = stdout.read().decode('utf-8', errors='replace')
        if env_config:
            # 隐藏敏感信息
            lines = env_config.split('\n')
            for line in lines:
                if '=' in line:
                    key, val = line.split('=', 1)
                    print(f"{key}={'*' * min(len(val), 10)}")
        else:
            print("❌ 未找到 Lark 认证配置")

        # 6. 测试 lark-cli 是否可用
        print("\n6️⃣ 测试 lark-cli 命令：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command(
            "which lark-cli && lark-cli --version 2>&1"
        )
        print(stdout.read().decode('utf-8', errors='replace'))

        ssh.close()

        print("\n" + "="*80)
        print("💡 可能的问题")
        print("="*80)
        print("""
1. init_time 太新，没有历史消息可拉取
2. cursor 已经在最新位置，没有新消息
3. Lark API 认证失败
4. lark-cli 命令不可用或配置错误
5. chat_id 配置错误
""")

    except Exception as e:
        print(f"❌ 错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
