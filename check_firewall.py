#!/usr/bin/env python3
"""
检查并配置腾讯云服务器防火墙，开放 5000 端口
"""

import os
import paramiko

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']

def run_remote_command(ssh, command):
    """在远程服务器执行命令"""
    print(f"[执行] {command}")
    stdin, stdout, stderr = ssh.exec_command(command)
    stdout.channel.recv_exit_status()

    output = stdout.read().decode('utf-8', errors='replace').strip()
    error = stderr.read().decode('utf-8', errors='replace').strip()

    if output:
        print(output)
    if error:
        print(f"[stderr] {error}")

    return output, error

def main():
    print("连接服务器并配置防火墙...")

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(SERVER_HOST, username=SERVER_USER, password=SERVER_PASSWORD)

    # 检查当前防火墙规则
    print("\n=== 检查当前防火墙状态 ===")
    run_remote_command(ssh, "ufw status || iptables -L -n | grep 5000 || echo '未使用 ufw/iptables'")

    # 尝试开放 5000 端口（ufw）
    print("\n=== 尝试用 ufw 开放 5000 端口 ===")
    run_remote_command(ssh, "ufw allow 5000/tcp || echo 'ufw 未安装'")

    # 尝试开放 5000 端口（iptables）
    print("\n=== 尝试用 iptables 开放 5000 端口 ===")
    run_remote_command(ssh, "iptables -I INPUT -p tcp --dport 5000 -j ACCEPT || echo 'iptables 配置失败'")

    # 检查服务是否在监听
    print("\n=== 检查 webhook 服务监听状态 ===")
    run_remote_command(ssh, "netstat -tlnp | grep :5000 || ss -tlnp | grep :5000")

    # 测试本地访问
    print("\n=== 测试本地访问 ===")
    run_remote_command(ssh, "curl -s http://localhost:5000/health")

    # 检查腾讯云安全组
    print("\n" + "="*60)
    print("⚠️  重要：还需要在腾讯云控制台配置安全组")
    print("="*60)
    print("1. 登录腾讯云控制台")
    print("2. 进入 云服务器 → 实例列表")
    print("3. 找到实例 43.133.197.160")
    print("4. 点击 安全组 → 配置规则")
    print("5. 添加入站规则:")
    print("   - 协议: TCP")
    print("   - 端口: 5000")
    print("   - 来源: 0.0.0.0/0 (或限制为 GitHub webhook IP)")
    print("   - 策略: 允许")

    ssh.close()

if __name__ == "__main__":
    main()
