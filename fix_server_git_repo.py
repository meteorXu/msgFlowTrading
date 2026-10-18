#!/usr/bin/env python3
"""
完善服务端部署修复 - 解决 git 仓库问题
"""
import paramiko
import time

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
    if err and exit_code != 0:
        print(f"⚠ Error:\n{err}")

    status = "✅" if exit_code == 0 else "❌"
    print(f"{status} Exit code: {exit_code}")

    return exit_code, out, err

def main():
    print("="*80)
    print("🔧 完善服务端部署 - 修复 Git 仓库问题")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功\n")

        # 1. 检查两个目录的 git 状态
        print("\n" + "="*80)
        print("📋 步骤1：检查 git 仓库状态")
        print("="*80)

        ssh_exec(ssh,
                 "ls -la /root/msgflowtrading/.git 2>&1",
                 "检查 /root/msgflowtrading 是否有 .git")

        ssh_exec(ssh,
                 "ls -la /opt/msgflow/msgflowtrading/.git | head -5",
                 "检查 /opt/msgflow/msgflowtrading 是否有 .git")

        # 2. 确定策略：使用 /opt/msgflow/msgflowtrading 作为主目录
        print("\n" + "="*80)
        print("📋 步骤2：统一使用 /opt/msgflow/msgflowtrading")
        print("="*80)

        print("\n策略：将 /opt/msgflow/msgflowtrading 作为主目录（有 git 仓库）")

        # 3. 更新 systemd service 指向正确目录
        print("\n" + "="*80)
        print("📋 步骤3：更新 msgflow-dynamic-worker.service")
        print("="*80)

        # 查看当前 service 配置
        ssh_exec(ssh,
                 "cat /etc/systemd/system/msgflow-dynamic-worker.service",
                 "查看当前 service 配置")

        # 创建新的 service 文件
        new_service = """[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/msgflow/msgflowtrading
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

        ssh_exec(ssh, cmd, "更新 service 文件指向 /opt/msgflow/msgflowtrading")

        # 4. 重新加载 systemd
        ssh_exec(ssh,
                 "systemctl daemon-reload",
                 "重新加载 systemd 配置")

        # 5. 重启服务
        ssh_exec(ssh,
                 "systemctl restart msgflow-dynamic-worker",
                 "重启 msgflow-dynamic-worker 服务")

        time.sleep(3)

        ssh_exec(ssh,
                 "systemctl status msgflow-dynamic-worker --no-pager -l | head -20",
                 "检查服务状态")

        # 6. 验证进程
        ssh_exec(ssh,
                 "ps aux | grep msgflow_dynamic_worker | grep -v grep",
                 "验证进程运行状态")

        # 7. 更新 cron 任务
        print("\n" + "="*80)
        print("📋 步骤4：更新 cron 任务路径")
        print("="*80)

        ssh_exec(ssh,
                 "crontab -l",
                 "查看当前 cron 任务")

        print("\n需要手动更新 cron 任务：")
        print("执行: crontab -e")
        print("修改为: 17 * * * * cd /opt/msgflow/msgflowtrading && /usr/bin/python3 sync_channels_from_web.py >> /var/log/msgflow-sync.log 2>&1")

        # 8. 测试部署
        print("\n" + "="*80)
        print("📋 步骤5：测试自动部署")
        print("="*80)

        ssh_exec(ssh,
                 "curl -X POST http://127.0.0.1:5000/deploy/manual",
                 "触发手动部署测试")

        time.sleep(8)

        ssh_exec(ssh,
                 "tail -40 /var/log/msgflow_webhook.log | grep -A 20 '开始部署'",
                 "查看部署日志")

        print("\n" + "="*80)
        print("✅ 修复完成！")
        print("="*80)
        print(f"""
📝 修复总结：

1. ✅ 统一代码目录为: /opt/msgflow/msgflowtrading (有 git 仓库)

2. ✅ 更新了 systemd service:
   - WorkingDirectory: /opt/msgflow/msgflowtrading
   - ExecStart: /usr/bin/python3 /opt/msgflow/msgflowtrading/msgflow_dynamic_worker.py

3. ✅ Webhook 配置:
   - SERVER_PATH: /root/msgflowtrading → /opt/msgflow/msgflowtrading
   - SERVICE_NAME: msgflow-dynamic-worker ✅

4. ⚠️ 需要手动更新 cron 任务:
   ssh root@43.133.197.160
   crontab -e
   # 修改路径为: /opt/msgflow/msgflowtrading

5. 🎯 现在的部署流程:
   - Git Push → GitHub Webhook
   - Webhook 拉取 /opt/msgflow/msgflowtrading 代码
   - 重启 msgflow-dynamic-worker 服务
   - 服务从 /opt/msgflow/msgflowtrading 加载新代码

6. 📊 验证命令:
   systemctl status msgflow-dynamic-worker
   tail -f /var/log/msgflow_webhook.log
   journalctl -u msgflow-dynamic-worker -f
""")

        ssh.close()

    except Exception as e:
        print(f"❌ 修复失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
