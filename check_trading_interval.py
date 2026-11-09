#!/usr/bin/env python3
"""
检查服务端 trading 运行状态和配置
"""
import os
import paramiko
import time

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def ssh_exec(ssh, command, description=""):
    """执行SSH命令"""
    print(f"\n{'='*60}")
    print(f"🔍 {description}")
    print(f"{'='*60}")
    stdin, stdout, stderr = ssh.exec_command(command)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode('utf-8', errors='replace').strip()
    err = stderr.read().decode('utf-8', errors='replace').strip()

    if out:
        print(f"✓ Output:\n{out}")
    if err and exit_code != 0:
        print(f"⚠ Error:\n{err}")

    status = "✅" if exit_code == 0 else "❌"
    print(f"{status} Exit code: {exit_code}")
    return exit_code, out, err

def main():
    print("="*80)
    print("🔍 检查服务端 Trading 运行状态")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功\n")

        # 1. 检查 msgflow_dynamic_worker.py 是什么
        print("\n" + "="*80)
        print("📋 第1步：检查 dynamic_worker 是什么")
        print("="*80)

        ssh_exec(ssh,
                 "head -50 /app/msgflowtrading/msgflow_dynamic_worker.py",
                 "查看 msgflow_dynamic_worker.py 内容")

        # 2. 检查进程实际在做什么
        print("\n" + "="*80)
        print("📋 第2步：检查运行的进程")
        print("="*80)

        ssh_exec(ssh,
                 "ps aux | grep msgflow | grep -v grep",
                 "查看所有 msgflow 相关进程")

        # 3. 检查最近的日志活动
        print("\n" + "="*80)
        print("📋 第3步：查看最近的日志活动")
        print("="*80)

        ssh_exec(ssh,
                 "journalctl -u msgflow-dynamic-worker --since '5 minutes ago' --no-pager | tail -50",
                 "查看最近5分钟的服务日志")

        # 4. 检查日志文件的更新时间
        ssh_exec(ssh,
                 "ls -lth /app/msgflowtrading/logs/*.log 2>/dev/null | head -10",
                 "查看日志文件更新时间")

        # 5. 查看 msgflow_dynamic_worker.py 如何调用 msgflowtrading.py
        ssh_exec(ssh,
                 "grep -n 'msgflowtrading.py\\|interval\\|sleep\\|30' /app/msgflowtrading/msgflow_dynamic_worker.py | head -20",
                 "查找调用和间隔配置")

        # 6. 检查环境变量和配置
        ssh_exec(ssh,
                 "systemctl show msgflow-dynamic-worker --property=Environment --no-pager",
                 "查看服务环境变量")

        ssh_exec(ssh,
                 "cat /app/msgflowtrading/.env 2>&1",
                 "查看 .env 配置")

        # 7. 检查 Web 配置（如果可访问）
        ssh_exec(ssh,
                 "curl -s https://msgflow.vip/api/admin/settings 2>&1 | head -100",
                 "尝试获取 Web 配置（需要认证）")

        # 8. 查看最近一次完整的执行周期
        print("\n" + "="*80)
        print("📋 第4步：分析执行周期")
        print("="*80)

        ssh_exec(ssh,
                 "journalctl -u msgflow-dynamic-worker --since '10 minutes ago' --no-pager | grep -E 'Batch done|interval=' | tail -20",
                 "查找批次执行和间隔信息")

        # 9. 检查是否有定时触发机制
        ssh_exec(ssh,
                 "grep -r 'while\\|schedule\\|Timer\\|loop' /app/msgflowtrading/msgflow_dynamic_worker.py | head -20",
                 "查找循环/定时机制")

        print("\n" + "="*80)
        print("📊 分析")
        print("="*80)

        print("""
可能的问题：
1. msgflow_dynamic_worker.py 可能只运行一次就退出
2. 间隔时间可能配置错误或未传递
3. Web 配置的 30 秒可能没有同步到服务端
4. 服务可能依赖外部调度（cron）而不是内部循环

需要确认：
- msgflow_dynamic_worker.py 的实际逻辑
- 它如何调用 msgflowtrading.py
- 间隔时间从哪里读取
""")

        ssh.close()

    except Exception as e:
        print(f"❌ 检查失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
