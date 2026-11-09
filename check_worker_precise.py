#!/usr/bin/env python3
"""
精确检查 worker 运行状态和配置
"""
import os
import paramiko
import json

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    print("="*80)
    print("🔍 精确检查 Dynamic Worker")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)

        # 1. 只看关键的执行逻辑部分
        print("\n1️⃣ Worker 主循环逻辑：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("sed -n '100,150p' /app/msgflowtrading/msgflow_dynamic_worker.py")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 2. 检查 Web API 配置
        print("\n2️⃣ Web API 配置：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("curl -s https://msgflow.vip/api/admin/settings | jq '.fetch_interval_seconds' 2>/dev/null || curl -s https://msgflow.vip/api/admin/settings")
        api_response = stdout.read().decode('utf-8', errors='replace').strip()
        print(f"fetch_interval_seconds: {api_response}")

        # 3. 检查最近10分钟的执行频率
        print("\n3️⃣ 最近的执行频率：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep -E '\\[Worker\\].*Running fetch|Batch done' | tail -15")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 4. 检查当前正在传递的 interval 参数
        print("\n4️⃣ 当前传递的 interval 参数：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("ps aux | grep 'msgflowtrading.py' | grep -v grep | head -5")
        processes = stdout.read().decode('utf-8', errors='replace')
        print(processes if processes else "未找到 msgflowtrading.py 进程")

        # 5. 检查 worker 是否正确调用了 API
        print("\n5️⃣ Worker 日志中的 API 调用：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep -i 'settings\\|interval\\|fetch' | head -20")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 6. 手动测试获取配置
        print("\n6️⃣ 手动测试获取配置：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("""
python3 << 'EOF'
import requests
try:
    response = requests.get("https://msgflow.vip/api/admin/settings", timeout=5)
    print(f"Status: {response.status_code}")
    if response.status_code == 200:
        data = response.json()
        print(f"fetch_interval_seconds: {data.get('fetch_interval_seconds')}")
    else:
        print(f"Response: {response.text[:200]}")
except Exception as e:
    print(f"Error: {e}")
EOF
""")
        print(stdout.read().decode('utf-8', errors='replace'))

        ssh.close()

        print("\n" + "="*80)
        print("💡 分析和建议")
        print("="*80)

    except Exception as e:
        print(f"❌ 错误: {e}")

if __name__ == "__main__":
    main()
