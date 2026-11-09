#!/usr/bin/env python3
"""
检查 dynamic_worker 完整逻辑和 Web API 配置
"""
import os
import paramiko

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    print("="*80)
    print("🔍 检查 Dynamic Worker 完整逻辑")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)

        # 1. 查看完整的 msgflow_dynamic_worker.py
        print("\n📄 msgflow_dynamic_worker.py 完整内容：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("cat /app/msgflowtrading/msgflow_dynamic_worker.py")
        content = stdout.read().decode('utf-8', errors='replace')
        print(content)

        # 2. 查看 Web API 返回的配置
        print("\n" + "="*60)
        print("🌐 Web API 配置：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("curl -s https://msgflow.vip/api/admin/settings 2>&1")
        settings = stdout.read().decode('utf-8', errors='replace')
        print(settings)

        # 3. 查看最近的 worker 日志（包含获取配置的日志）
        print("\n" + "="*60)
        print("📋 Worker 运行日志（查找配置获取）：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | grep -i 'interval\\|fetch\\|config\\|Worker' | tail -30")
        logs = stdout.read().decode('utf-8', errors='replace')
        print(logs)

        # 4. 检查执行频率
        print("\n" + "="*60)
        print("⏱️ 执行频率分析：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep 'Running fetch' | tail -20")
        fetch_logs = stdout.read().decode('utf-8', errors='replace')
        if fetch_logs:
            print(fetch_logs)
        else:
            print("未找到 'Running fetch' 日志，检查其他关键词...")
            stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep -E 'start|Batch done' | tail -20")
            print(stdout.read().decode('utf-8', errors='replace'))

        ssh.close()

        print("\n" + "="*80)
        print("📊 分析")
        print("="*80)
        print("""
根据日志分析：
1. Worker 正在运行，有 while True 循环
2. interval=None 说明传递给 msgflowtrading.py 的参数是 None
3. 需要检查：
   - Web API 是否返回了 fetch_interval_seconds
   - Dynamic worker 是否正确读取并传递了这个值
   - 如果 API 返回 30，worker 应该每 30 秒执行一次
""")

    except Exception as e:
        print(f"❌ 错误: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
