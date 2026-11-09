#!/usr/bin/env python3
"""
服务端部署诊断脚本 - 检查 msgflowtrading 服务端运行状态
对比本地 Windows GUI 启动与服务端 Linux 启动流程差异
"""
import os
import paramiko
import json
from datetime import datetime

# 服务器配置
SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']
SERVER_PATH = "/app/msgflowtrading"

def ssh_exec(ssh, command, description=""):
    """执行SSH命令并返回结果"""
    print(f"\n{'='*60}")
    print(f"🔍 {description or command}")
    print(f"{'='*60}")
    stdin, stdout, stderr = ssh.exec_command(command)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode('utf-8', errors='replace').strip()
    err = stderr.read().decode('utf-8', errors='replace').strip()

    if out:
        print(f"✓ Output:\n{out}")
    if err:
        print(f"⚠ Error:\n{err}")
    if exit_code != 0:
        print(f"❌ Exit code: {exit_code}")

    return exit_code, out, err

def main():
    print("="*80)
    print("🚀 MsgFlowTrading 服务端部署诊断")
    print("="*80)
    print(f"服务器: {SERVER_IP}")
    print(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("="*80)

    try:
        # 连接服务器
        print("\n📡 正在连接服务器...")
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功")

        # 1. 检查进程运行状态
        print("\n" + "="*80)
        print("📋 第1部分：检查当前运行的进程")
        print("="*80)

        ssh_exec(ssh,
                 "ps aux | grep -E 'msgflowtrading|ocr_queue_consumer' | grep -v grep",
                 "检查 msgflowtrading 和 OCR consumer 进程")

        # 2. 检查 systemd service
        print("\n" + "="*80)
        print("📋 第2部分：检查 systemd 服务")
        print("="*80)

        ssh_exec(ssh,
                 "systemctl list-units --all --type=service | grep msgflow",
                 "查找所有 msgflow 相关的 systemd 服务")

        ssh_exec(ssh,
                 "ls -la /etc/systemd/system/msgflow*.service 2>/dev/null || echo 'No systemd service files found'",
                 "检查 systemd service 文件是否存在")

        # 3. 检查 cron 配置
        print("\n" + "="*80)
        print("📋 第3部分：检查 cron 定时任务")
        print("="*80)

        ssh_exec(ssh,
                 "crontab -l 2>/dev/null || echo 'No user crontab'",
                 "检查用户 crontab")

        ssh_exec(ssh,
                 "ls -la /etc/cron.d/msgflow* 2>/dev/null && cat /etc/cron.d/msgflow* 2>/dev/null || echo 'No cron.d files found'",
                 "检查 /etc/cron.d/ 下的 msgflow 配置")

        # 4. 检查 webhook 服务
        print("\n" + "="*80)
        print("📋 第4部分：检查 Webhook 服务")
        print("="*80)

        ssh_exec(ssh,
                 "systemctl status msgflow-webhook --no-pager -l",
                 "检查 webhook 服务状态")

        ssh_exec(ssh,
                 "tail -50 /var/log/msgflow_webhook.log 2>/dev/null || echo 'Webhook log not found'",
                 "查看最近50行 webhook 日志")

        # 5. 检查代码目录
        print("\n" + "="*80)
        print("📋 第5部分：检查代码目录和配置")
        print("="*80)

        ssh_exec(ssh,
                 f"ls -la {SERVER_PATH}/ | head -30",
                 "检查项目目录内容")

        ssh_exec(ssh,
                 f"cd {SERVER_PATH} && git log -3 --oneline",
                 "查看最近3次 git 提交")

        ssh_exec(ssh,
                 f"cd {SERVER_PATH} && git status",
                 "检查 git 工作目录状态")

        # 6. 检查 Python 环境
        print("\n" + "="*80)
        print("📋 第6部分：检查 Python 环境")
        print("="*80)

        ssh_exec(ssh,
                 "python3 --version",
                 "检查 Python 版本")

        ssh_exec(ssh,
                 f"cd {SERVER_PATH} && python3 -c 'import sys; print(sys.executable)'",
                 "检查 Python 解释器路径")

        # 7. 检查日志文件
        print("\n" + "="*80)
        print("📋 第7部分：检查日志文件")
        print("="*80)

        ssh_exec(ssh,
                 f"ls -lah {SERVER_PATH}/logs/ 2>/dev/null | tail -20 || echo 'No logs directory'",
                 "检查日志目录")

        ssh_exec(ssh,
                 f"find {SERVER_PATH}/logs -name 'msgflowtrading_*.log' -mtime -1 -exec tail -20 {{}} \\; 2>/dev/null || echo 'No recent msgflowtrading logs'",
                 "查看最近的 msgflowtrading 日志")

        # 8. 检查启动脚本
        print("\n" + "="*80)
        print("📋 第8部分：检查启动脚本")
        print("="*80)

        ssh_exec(ssh,
                 f"ls -la {SERVER_PATH}/*.sh {SERVER_PATH}/*.py 2>/dev/null | grep -E 'start|run|deploy'",
                 "查找启动相关的脚本")

        # 9. 网络和端口
        print("\n" + "="*80)
        print("📋 第9部分：检查网络和端口")
        print("="*80)

        ssh_exec(ssh,
                 "netstat -tlnp | grep -E ':5000|python' || ss -tlnp | grep -E ':5000|python'",
                 "检查 webhook 端口 5000 是否监听")

        # 生成诊断总结
        print("\n" + "="*80)
        print("📊 诊断总结")
        print("="*80)

        # 再次检查关键信息用于总结
        _, ps_out, _ = ssh.exec_command("ps aux | grep -E 'msgflowtrading|ocr_queue_consumer' | grep -v grep")
        processes = ps_out.read().decode('utf-8', errors='replace').strip()

        _, systemd_out, _ = ssh.exec_command("systemctl list-units --all --type=service | grep msgflow")
        systemd = systemd_out.read().decode('utf-8', errors='replace').strip()

        _, cron_out, _ = ssh.exec_command("crontab -l 2>/dev/null; cat /etc/cron.d/msgflow* 2>/dev/null")
        cron = cron_out.read().decode('utf-8', errors='replace').strip()

        print(f"""
🔍 关键发现：

1. 运行中的进程：
   {'✅ 发现运行中的进程' if processes else '❌ 没有找到运行中的进程'}

2. Systemd 服务：
   {'✅ 找到 systemd 服务' if systemd else '❌ 没有找到 systemd 服务'}

3. Cron 定时任务：
   {'✅ 找到 cron 配置' if cron else '❌ 没有找到 cron 配置'}

4. 启动方式判断：
""")

        if systemd:
            print("   📌 服务端可能使用 systemd 方式运行")
        elif cron:
            print("   📌 服务端可能使用 cron 方式运行")
        elif processes:
            print("   📌 服务端有进程在运行，但未找到调度机制")
        else:
            print("   ⚠️  服务端似乎没有在运行")

        print(f"""
💡 对比本地 Windows GUI：
   - 本地：scheduler_gui.ps1 → Windows Task Scheduler → msgflowtrading.ps1
   - 服务端：需要根据上述诊断结果确定实际启动方式

🔧 Webhook 部署问题：
   webhook_server.py 中执行 'systemctl restart msgflowtrading'
   但服务端可能没有这个 systemd service

📋 建议的下一步：
   1. 如果服务端使用 cron：修改 webhook_server.py 使用 pkill 方式
   2. 如果没有调度机制：创建 systemd service 或 cron 任务
   3. 修复后测试：curl -X POST http://{SERVER_IP}:5000/deploy/manual
""")

        ssh.close()
        print("\n✅ 诊断完成")

    except paramiko.AuthenticationException:
        print("❌ SSH 认证失败，请检查用户名和密码")
    except paramiko.SSHException as e:
        print(f"❌ SSH 连接错误: {e}")
    except Exception as e:
        print(f"❌ 诊断过程出错: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
