#!/usr/bin/env python3
"""
快速检查 trading 配置和运行状态
"""
import os
import paramiko

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def main():
    print("🔍 快速检查 Trading 状态...")

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)

        # 1. 查看 msgflow_dynamic_worker.py 的前30行
        print("\n" + "="*60)
        print("1. msgflow_dynamic_worker.py 内容：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("head -30 /app/msgflowtrading/msgflow_dynamic_worker.py")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 2. 查看最近的执行日志
        print("\n" + "="*60)
        print("2. 最近的批次执行：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep 'Batch done\\|interval=' | tail -10")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 3. 查看进程
        print("\n" + "="*60)
        print("3. 运行的进程：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("ps aux | grep 'msgflow' | grep -v grep")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 4. 检查是否有循环逻辑
        print("\n" + "="*60)
        print("4. 查找循环/定时逻辑：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("grep -n 'while\\|sleep\\|schedule' /app/msgflowtrading/msgflow_dynamic_worker.py | head -10")
        print(stdout.read().decode('utf-8', errors='replace'))

        # 5. 查看服务如何调用
        print("\n" + "="*60)
        print("5. Service 配置：")
        print("="*60)
        stdin, stdout, stderr = ssh.exec_command("cat /etc/systemd/system/msgflow-dynamic-worker.service")
        print(stdout.read().decode('utf-8', errors='replace'))

        ssh.close()

    except Exception as e:
        print(f"❌ 错误: {e}")

if __name__ == "__main__":
    main()
