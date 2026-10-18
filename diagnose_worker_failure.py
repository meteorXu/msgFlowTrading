#!/usr/bin/env python3
"""
诊断并修复 msgflow-dynamic-worker 启动失败问题
"""
import paramiko

SERVER_IP = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = "Xulx1108"

def ssh_exec(ssh, command, description=""):
    """执行SSH命令"""
    print(f"\n{'='*60}")
    print(f"🔧 {description}")
    print(f"{'='*60}")
    stdin, stdout, stderr = ssh.exec_command(command)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode('utf-8', errors='replace').strip()
    err = stderr.read().decode('utf-8', errors='replace').strip()

    if out:
        print(f"✓ Output:\n{out}")
    if err:
        print(f"⚠ Error:\n{err}")

    status = "✅" if exit_code == 0 else "❌"
    print(f"{status} Exit code: {exit_code}")
    return exit_code, out, err

def main():
    print("="*80)
    print("🔧 诊断 msgflow-dynamic-worker 启动失败")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功\n")

        # 1. 查看详细错误日志
        print("\n" + "="*80)
        print("📋 步骤1：查看服务启动错误")
        print("="*80)

        ssh_exec(ssh,
                 "journalctl -u msgflow-dynamic-worker -n 50 --no-pager",
                 "查看最近50行服务日志")

        # 2. 检查文件是否存在
        print("\n" + "="*80)
        print("📋 步骤2：检查文件和依赖")
        print("="*80)

        ssh_exec(ssh,
                 "ls -la /opt/msgflow/msgflowtrading/msgflow_dynamic_worker.py",
                 "检查 worker 文件是否存在")

        ssh_exec(ssh,
                 "ls -la /opt/msgflow/msgflowtrading/.env 2>&1",
                 "检查 .env 文件")

        ssh_exec(ssh,
                 "cat /root/msgflowtrading/.env 2>&1",
                 "查看旧的 .env 文件内容")

        # 3. 手动测试运行
        ssh_exec(ssh,
                 "cd /opt/msgflow/msgflowtrading && /usr/bin/python3 msgflow_dynamic_worker.py 2>&1 | head -20",
                 "手动测试运行（前20行输出）")

        # 4. 修复方案：复制 .env 和更新 service
        print("\n" + "="*80)
        print("📋 步骤3：修复配置")
        print("="*80)

        # 复制 .env 文件
        ssh_exec(ssh,
                 "cp /root/msgflowtrading/.env /opt/msgflow/msgflowtrading/.env 2>&1 || echo '.env copy skipped'",
                 "复制 .env 文件")

        # 更新 service 配置，包含 EnvironmentFile
        new_service = """[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/msgflow/msgflowtrading
EnvironmentFile=-/opt/msgflow/msgflowtrading/.env
Environment="PYTHONIOENCODING=utf-8"
ExecStart=/usr/bin/python3 /opt/msgflow/msgflowtrading/msgflow_dynamic_worker.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
"""

        cmd = f"""cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'SERVICE_EOF'
{new_service}
SERVICE_EOF"""

        ssh_exec(ssh, cmd, "更新 service 配置（包含 EnvironmentFile）")

        ssh_exec(ssh,
                 "systemctl daemon-reload",
                 "重新加载 systemd")

        ssh_exec(ssh,
                 "systemctl restart msgflow-dynamic-worker",
                 "重启服务")

        import time
        time.sleep(3)

        ssh_exec(ssh,
                 "systemctl status msgflow-dynamic-worker --no-pager -l",
                 "检查服务状态")

        ssh_exec(ssh,
                 "ps aux | grep msgflow_dynamic_worker | grep -v grep",
                 "检查进程")

        # 5. 如果还是失败，查看最新日志
        ssh_exec(ssh,
                 "journalctl -u msgflow-dynamic-worker -n 30 --no-pager",
                 "查看最新日志")

        # 6. 更新 webhook 的 SERVER_PATH
        print("\n" + "="*80)
        print("📋 步骤4：更新 webhook SERVER_PATH")
        print("="*80)

        ssh_exec(ssh,
                 "sed -i 's|SERVER_PATH = \"/root/msgflowtrading\"|SERVER_PATH = \"/opt/msgflow/msgflowtrading\"|g' /opt/msgflow/msgflowtrading/webhook_server.py",
                 "更新 webhook SERVER_PATH")

        ssh_exec(ssh,
                 "systemctl restart msgflow-webhook",
                 "重启 webhook 服务")

        time.sleep(2)

        # 7. 最终测试
        print("\n" + "="*80)
        print("📋 步骤5：测试部署")
        print("="*80)

        ssh_exec(ssh,
                 "curl -X POST http://127.0.0.1:5000/deploy/manual",
                 "触发手动部署")

        time.sleep(5)

        ssh_exec(ssh,
                 "tail -30 /var/log/msgflow_webhook.log",
                 "查看 webhook 日志")

        print("\n" + "="*80)
        print("✅ 诊断和修复完成")
        print("="*80)

        ssh.close()

    except Exception as e:
        print(f"❌ 执行失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
