#!/usr/bin/env python3
"""
验证自动部署结果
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
    print("🧪 验证自动部署测试结果")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功\n")

        # 等待部署完成
        print("⏳ 等待 webhook 处理部署...")
        time.sleep(5)

        # 1. 检查 webhook 日志
        print("\n" + "="*80)
        print("📋 第1步：检查 Webhook 是否收到推送")
        print("="*80)

        ssh_exec(ssh,
                 "tail -60 /var/log/msgflow_webhook.log | grep -A 40 'test: verify auto deploy' || tail -60 /var/log/msgflow_webhook.log | grep -A 40 '收到 GitHub webhook'",
                 "查看 Webhook 日志（最近的部署）")

        # 2. 检查文件是否同步
        print("\n" + "="*80)
        print("📋 第2步：验证文件同步")
        print("="*80)

        ssh_exec(ssh,
                 "ls -la /app/msgflowtrading/AUTO_DEPLOY_TEST.md 2>&1",
                 "检查测试文件是否同步到运行目录")

        ssh_exec(ssh,
                 "head -20 /app/msgflowtrading/AUTO_DEPLOY_TEST.md 2>&1 || echo 'File not found'",
                 "查看测试文件内容")

        # 3. 检查 msgflowtrading.py 是否有平台标识
        ssh_exec(ssh,
                 "grep -n '_PLATFORM\|_HOSTNAME\|_LOG_PREFIX\|def log' /app/msgflowtrading/msgflowtrading.py | head -20",
                 "验证平台日志标识代码")

        # 4. 检查服务状态
        print("\n" + "="*80)
        print("📋 第3步：检查服务运行状态")
        print("="*80)

        ssh_exec(ssh,
                 "systemctl status msgflow-dynamic-worker --no-pager -l | head -20",
                 "检查 worker 服务状态")

        ssh_exec(ssh,
                 "ps aux | grep msgflow_dynamic_worker | grep -v grep",
                 "检查进程")

        # 5. 检查最新日志是否有平台标识
        print("\n" + "="*80)
        print("📋 第4步：验证日志平台标识")
        print("="*80)

        ssh_exec(ssh,
                 "journalctl -u msgflow-dynamic-worker --since '2 minutes ago' --no-pager | grep -E '\\[Linux@|\\[Windows@' | head -10 || echo 'No platform logs yet (service may need time to generate logs)'",
                 "查找带平台标识的日志")

        # 6. 检查 git 状态
        print("\n" + "="*80)
        print("📋 第5步：检查 Git 同步状态")
        print("="*80)

        ssh_exec(ssh,
                 "cd /app/msgflowtrading && git log -1 --oneline",
                 "查看 git 最新提交")

        ssh_exec(ssh,
                 "cd /app/msgflowtrading && git log -1 --oneline 2>&1 || echo 'Not a git repo (expected - this is the run directory)'",
                 "查看运行目录 git 状态")

        # 生成测试报告
        print("\n" + "="*80)
        print("📊 测试结果汇总")
        print("="*80)

        # 再次获取关键信息
        _, webhook_log, _ = ssh.exec_command("tail -100 /var/log/msgflow_webhook.log | grep -c 'GitHub webhook' || echo 0")
        webhook_count = webhook_log.read().decode().strip()

        _, test_file, _ = ssh.exec_command("test -f /app/msgflowtrading/AUTO_DEPLOY_TEST.md && echo 'EXISTS' || echo 'NOT FOUND'")
        test_file_status = test_file.read().decode().strip()

        _, platform_code, _ = ssh.exec_command("grep -c '_LOG_PREFIX' /app/msgflowtrading/msgflowtrading.py || echo 0")
        platform_code_count = platform_code.read().decode().strip()

        _, service_status, _ = ssh.exec_command("systemctl is-active msgflow-dynamic-worker")
        service_active = service_status.read().decode().strip()

        print(f"""
✅ 自动部署测试结果：

1. Webhook 接收 ({'✅ 正常' if int(webhook_count) > 0 else '❌ 未收到'}):
   - 收到 webhook 事件数: {webhook_count}

2. 文件同步 ({'✅ 成功' if test_file_status == 'EXISTS' else '❌ 失败'}):
   - AUTO_DEPLOY_TEST.md: {test_file_status}

3. 平台日志代码 ({'✅ 已更新' if int(platform_code_count) > 0 else '❌ 未更新'}):
   - _LOG_PREFIX 代码行数: {platform_code_count}

4. 服务状态 ({'✅ 运行中' if service_active == 'active' else '⚠️ ' + service_active}):
   - msgflow-dynamic-worker: {service_active}

总结:
{'🎉 所有测试通过！自动部署流程正常工作。' if (test_file_status == 'EXISTS' and service_active == 'active' and int(platform_code_count) > 0) else '⚠️ 部分测试未通过，请查看上方详细日志。'}

下一步验证:
- 等待服务运行产生新日志（约1-2分钟）
- 检查日志是否显示 [Linux@VM-0-6-debian] 前缀
- 对比本地日志显示 [Windows@hostname] 前缀
""")

        ssh.close()

    except Exception as e:
        print(f"❌ 验证失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
