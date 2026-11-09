#!/usr/bin/env python3
"""
部署 msgflowtrading 到腾讯云服务器
使用方法: python deploy_to_tencent.py
"""

import paramiko
import os
import sys
from pathlib import Path
import json

# 服务器配置
SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASSWORD = os.environ['MSG_SSH_PASSWORD']
SERVER_PATH = "/app/msgflowtrading"

# 本地路径
LOCAL_PATH = Path(__file__).parent

def run_remote_command(ssh, command, ignore_error=False):
    """在远程服务器执行命令"""
    print(f"[远程执行] {command}")
    stdin, stdout, stderr = ssh.exec_command(command)
    exit_code = stdout.channel.recv_exit_status()

    output = stdout.read().decode('utf-8', errors='replace').strip()
    error = stderr.read().decode('utf-8', errors='replace').strip()

    if output:
        print(output)
    if error and not ignore_error:
        print(f"[stderr] {error}")

    if exit_code != 0 and not ignore_error:
        raise Exception(f"命令执行失败: {command}")

    return output, error, exit_code

def upload_file(sftp, local_path, remote_path):
    """上传文件到服务器"""
    print(f"[上传] {local_path} -> {remote_path}")
    sftp.put(str(local_path), remote_path)

def upload_directory(sftp, ssh, local_dir, remote_dir):
    """递归上传目录"""
    try:
        sftp.stat(remote_dir)
    except:
        run_remote_command(ssh, f"mkdir -p {remote_dir}")

    for item in os.listdir(local_dir):
        local_path = os.path.join(local_dir, item)
        remote_path = f"{remote_dir}/{item}"

        # 跳过不需要的文件和目录
        skip_items = {'.git', '__pycache__', '.claude', 'tmp_state', 'logs',
                     'lark_auth_qr.png', '*.db', '.cur', '.json.tmp', '_notify_*'}
        if any(item.startswith(s.replace('*', '')) or item == s for s in skip_items):
            continue

        if os.path.isfile(local_path):
            upload_file(sftp, local_path, remote_path)
        elif os.path.isdir(local_path):
            upload_directory(sftp, ssh, local_path, remote_path)

def check_server_environment(ssh):
    """检查服务器环境"""
    print("\n" + "="*60)
    print("检查服务器环境...")
    print("="*60)

    # 检查 Python
    try:
        output, _, _ = run_remote_command(ssh, "python3 --version", ignore_error=True)
        print(f"✓ Python: {output}")
    except:
        print("✗ Python 未安装")
        return False

    # 检查 pip
    try:
        run_remote_command(ssh, "python3 -m pip --version", ignore_error=True)
        print("✓ pip 已安装")
    except:
        print("✗ pip 未安装")
        return False

    # 检查 Node.js
    try:
        output, _, _ = run_remote_command(ssh, "node --version", ignore_error=True)
        print(f"✓ Node.js: {output}")
    except:
        print("✗ Node.js 未安装")
        return False

    return True

def install_dependencies(ssh):
    """安装依赖"""
    print("\n" + "="*60)
    print("安装依赖...")
    print("="*60)

    # 安装 Python 依赖
    print("安装 Python 依赖...")
    run_remote_command(ssh, "python3 -m pip install requests anthropic Pillow -i https://pypi.tuna.tsinghua.edu.cn/simple", ignore_error=True)

    # 安装 lark-cli
    print("安装 lark-cli...")
    run_remote_command(ssh, "npm install -g @larksuite/cli", ignore_error=True)

def setup_lark_auth(ssh, sftp):
    """设置 lark-cli 授权"""
    print("\n" + "="*60)
    print("设置 lark-cli 授权...")
    print("="*60)

    # 检查本地是否有 lark-cli 配置
    local_lark_config = Path.home() / ".lark-cli"
    if not local_lark_config.exists():
        print("✗ 本地未找到 lark-cli 配置，需要先在本地完成授权")
        return False

    # 上传 lark-cli 配置到服务器
    print("上传 lark-cli 配置...")
    run_remote_command(ssh, "mkdir -p /root/.lark-cli")

    for config_file in local_lark_config.glob("*"):
        if config_file.is_file():
            remote_config_path = f"/root/.lark-cli/{config_file.name}"
            upload_file(sftp, config_file, remote_config_path)

    # 配置 lark-cli 为 user 身份
    run_remote_command(ssh, "lark-cli config default-as user")

    # 验证授权
    print("验证 lark-cli 授权...")
    output, error, code = run_remote_command(ssh, "lark-cli doctor", ignore_error=True)

    return True

def deploy_code(ssh, sftp):
    """部署代码"""
    print("\n" + "="*60)
    print("部署代码...")
    print("="*60)

    # 创建服务器目录
    run_remote_command(ssh, f"mkdir -p {SERVER_PATH}")
    run_remote_command(ssh, f"mkdir -p {SERVER_PATH}/tmp_state")
    run_remote_command(ssh, f"mkdir -p {SERVER_PATH}/logs")

    # 上传 Python 文件
    python_files = [
        "msgflowtrading.py",
        "msgflow_worker.py",
        "lark_client.py",
        "content_filter.py",
        "notifier.py",
    ]

    for file in python_files:
        local_file = LOCAL_PATH / file
        if local_file.exists():
            upload_file(sftp, local_file, f"{SERVER_PATH}/{file}")

    # 上传配置文件
    config_file = LOCAL_PATH / "sync_config.json"
    if config_file.exists():
        upload_file(sftp, config_file, f"{SERVER_PATH}/sync_config.json")

    # 上传 PowerShell 脚本（虽然 Linux 不用，但保持一致）
    ps_files = ["msgflowtrading.ps1", "utf8_python.ps1"]
    for file in ps_files:
        local_file = LOCAL_PATH / file
        if local_file.exists():
            upload_file(sftp, local_file, f"{SERVER_PATH}/{file}")

def setup_cron_job(ssh):
    """设置定时任务"""
    print("\n" + "="*60)
    print("设置定时任务...")
    print("="*60)

    # 创建执行脚本
    run_script = f"""#!/bin/bash
cd {SERVER_PATH}
python3 msgflowtrading.py >> logs/cron_$(date +\\%Y-\\%m-\\%d).log 2>&1
"""

    # 上传执行脚本
    stdin, stdout, stderr = ssh.exec_command(f"cat > {SERVER_PATH}/run.sh")
    stdin.write(run_script)
    stdin.channel.shutdown_write()
    stdout.channel.recv_exit_status()

    run_remote_command(ssh, f"chmod +x {SERVER_PATH}/run.sh")

    # 添加 cron 任务 (每5分钟执行一次)
    cron_line = f"*/5 * * * * {SERVER_PATH}/run.sh"

    # 获取现有 crontab
    output, _, code = run_remote_command(ssh, "crontab -l", ignore_error=True)

    # 检查是否已存在
    if cron_line in output:
        print("定时任务已存在")
    else:
        # 添加新任务
        new_crontab = output + "\n" + cron_line if output else cron_line
        stdin, stdout, stderr = ssh.exec_command("crontab -")
        stdin.write(new_crontab)
        stdin.channel.shutdown_write()
        stdout.channel.recv_exit_status()
        print("✓ 已添加定时任务（每5分钟执行一次）")

def main():
    print("""
╔═══════════════════════════════════════════════════════════╗
║        msgflowtrading 腾讯云服务器部署脚本                 ║
║        服务器: 43.133.197.160                             ║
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

        # 检查环境
        if not check_server_environment(ssh):
            print("\n环境检查失败，请先安装必要的依赖")
            return

        # 安装依赖
        install_dependencies(ssh)

        # 部署代码
        deploy_code(ssh, sftp)

        # 设置 lark-cli 授权
        if not setup_lark_auth(ssh, sftp):
            print("\n警告: lark-cli 授权失败，需要手动配置")

        # 设置定时任务
        setup_cron_job(ssh)

        # 手动运行一次测试
        print("\n" + "="*60)
        print("运行测试...")
        print("="*60)
        run_remote_command(ssh, f"cd {SERVER_PATH} && python3 msgflowtrading.py", ignore_error=True)

        print("\n" + "="*60)
        print("✅ 部署完成！")
        print("="*60)
        print(f"服务器路径: {SERVER_PATH}")
        print("定时任务: 每5分钟执行一次")
        print(f"查看日志: ssh {SERVER_USER}@{SERVER_HOST} 'tail -f {SERVER_PATH}/logs/cron_$(date +%Y-%m-%d).log'")

        sftp.close()
        ssh.close()

    except Exception as e:
        print(f"\n✗ 部署失败: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
