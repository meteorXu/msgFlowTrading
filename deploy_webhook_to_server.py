#!/usr/bin/env python3
"""
简化的 webhook 部署脚本 - 直接设置 systemd 服务
"""

import paramiko
import os

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']
SERVER_PATH = "/app/msgflowtrading"

def run_remote_command(ssh, command, ignore_error=False):
    """在远程服务器执行命令"""
    print(f"[远程执行] {command}")
    stdin, stdout, stderr = ssh.exec_command(command)
    exit_code = stdout.channel.recv_exit_status()

    output = stdout.read().decode('utf-8', errors='replace').strip()
    error = stderr.read().decode('utf-8', errors='replace').strip()

    if output:
        print(output)
    if error:
        print(f"[stderr] {error}")

    return output, error, exit_code

def upload_file(sftp, local_path, remote_path):
    """上传文件到服务器"""
    print(f"[上传] {local_path} -> {remote_path}")
    sftp.put(str(local_path), remote_path)

def main():
    print("""
╔═══════════════════════════════════════════════════════════╗
║     为 msgflowtrading 部署 webhook CI/CD                   ║
║     服务器: 43.133.197.160                                ║
╚═══════════════════════════════════════════════════════════╝
    """)

    try:
        # 连接服务器
        print(f"连接服务器 {SERVER_HOST}...")
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)
        sftp = ssh.open_sftp()
        print("✓ 连接成功")

        # 上传 webhook 服务器脚本
        print("\n" + "="*60)
        print("上传 webhook 服务器脚本...")
        print("="*60)
        upload_file(sftp, "E:/msgflow/msgflowtrading/webhook_server.py",
                   f"{SERVER_PATH}/webhook_server.py")

        # 尝试安装 Flask
        print("\n" + "="*60)
        print("安装 Flask...")
        print("="*60)

        # 方法1: 尝试 apt-get 安装
        output, error, code = run_remote_command(ssh, "apt-get update && apt-get install -y python3-flask python3-gunicorn", ignore_error=True)

        if code != 0:
            # 方法2: 尝试 pip install
            print("\napt-get 安装失败，尝试 pip install...")
            output, error, code = run_remote_command(ssh, "python3 -m ensurepip --upgrade", ignore_error=True)
            run_remote_command(ssh, "python3 -m pip install flask gunicorn", ignore_error=True)

        # 创建 systemd 服务文件
        print("\n" + "="*60)
        print("创建 systemd 服务文件...")
        print("="*60)

        service_content = f"""[Unit]
Description=msgFlow Webhook Service
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory={SERVER_PATH}
ExecStart=/usr/bin/python3 {SERVER_PATH}/webhook_server.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
"""

        # 上传 service 文件
        stdin, stdout, stderr = ssh.exec_command("cat > /etc/systemd/system/msgflow-webhook.service")
        stdin.write(service_content)
        stdin.channel.shutdown_write()
        stdout.channel.recv_exit_status()
        print("✓ Service 文件已创建")

        # 启动服务
        print("\n启动 webhook 服务...")
        run_remote_command(ssh, "systemctl daemon-reload", ignore_error=True)
        run_remote_command(ssh, "systemctl enable msgflow-webhook.service", ignore_error=True)
        run_remote_command(ssh, "systemctl start msgflow-webhook.service", ignore_error=True)

        # 等待服务启动
        import time
        time.sleep(2)

        # 检查服务状态
        print("\n检查服务状态...")
        output, error, code = run_remote_command(ssh, "systemctl status msgflow-webhook.service", ignore_error=True)

        # 测试健康检查
        print("\n测试 webhook...")
        output, error, code = run_remote_command(ssh, "curl -s http://localhost:5000/health", ignore_error=True)
        if "ok" in output:
            print("✓ Webhook 服务正常运行")
        else:
            print("⚠ Webhook 服务可能未启动，请检查日志")

        print("\n" + "="*60)
        print("✅ Webhook CI/CD 部署完成")
        print("="*60)
        print("\nWebhook 地址:")
        print("  GitLab:  http://43.133.197.160:5000/webhook/gitlab")
        print("  GitHub:  http://43.133.197.160:5000/webhook/github")
        print("\nWebhook Secret: msgflow-2024-secret")
        print("\n手动触发部署:")
        print("  curl -X POST http://43.133.197.160:5000/deploy/manual")
        print("\n查看日志:")
        print("  journalctl -u msgflow-webhook.service -f")
        print("  或")
        print("  tail -f /var/log/msgflow_webhook.log")

        sftp.close()
        ssh.close()

    except Exception as e:
        print(f"\n✗ 部署失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
