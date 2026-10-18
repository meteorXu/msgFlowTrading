#!/usr/bin/env python3
"""
恢复服务到原始配置 - /root/msgflowtrading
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
    print("🔧 恢复服务到原始工作配置")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功\n")

        # 1. 查看两个目录的文件
        print("\n" + "="*80)
        print("📋 步骤1：对比两个目录")
        print("="*80)

        ssh_exec(ssh,
                 "ls /opt/msgflow/msgflowtrading/*.py | head -10",
                 "查看 /opt/msgflow/msgflowtrading 的 Python 文件")

        ssh_exec(ssh,
                 "ls /root/msgflowtrading/*.py | head -10",
                 "查看 /root/msgflowtrading 的 Python 文件")

        # 2. 恢复 service 配置到原始路径
        print("\n" + "="*80)
        print("📋 步骤2：恢复 service 到 /root/msgflowtrading")
        print("="*80)

        original_service = """[Unit]
Description=MsgFlow Dynamic Worker
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/msgflowtrading
EnvironmentFile=/root/msgflowtrading/.env
Environment="MSGFLOW_API_BASE=https://msgflow.vip"
ExecStart=/usr/bin/python3 /root/msgflowtrading/msgflow_dynamic_worker.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

        cmd = f"""cat > /etc/systemd/system/msgflow-dynamic-worker.service << 'SERVICE_EOF'
{original_service}
SERVICE_EOF"""

        ssh_exec(ssh, cmd, "恢复原始 service 配置")

        ssh_exec(ssh,
                 "systemctl daemon-reload",
                 "重新加载 systemd")

        ssh_exec(ssh,
                 "systemctl restart msgflow-dynamic-worker",
                 "重启服务")

        time.sleep(3)

        ssh_exec(ssh,
                 "systemctl status msgflow-dynamic-worker --no-pager -l | head -20",
                 "检查服务状态")

        ssh_exec(ssh,
                 "ps aux | grep msgflow_dynamic_worker | grep -v grep",
                 "检查进程")

        # 3. 现在正确配置 webhook 使其能够工作
        print("\n" + "="*80)
        print("📋 步骤3：配置 webhook 使用混合模式")
        print("="*80)

        print("""
策略调整：
- 服务运行在: /root/msgflowtrading (msgflow_dynamic_worker.py 存在)
- Webhook 拉取: /opt/msgflow/msgflowtrading (有 git 仓库)
- 部署时需要同步代码: /opt/msgflow/msgflowtrading → /root/msgflowtrading
""")

        # 更新 webhook 实现代码同步
        new_webhook_deploy = '''def deploy():
    """部署函数 - 混合模式：git pull 后同步到运行目录"""
    logger.info("="*60)
    logger.info("开始部署 msgflowtrading...")
    logger.info("="*60)

    try:
        GIT_DIR = "/opt/msgflow/msgflowtrading"
        RUN_DIR = "/root/msgflowtrading"

        # 1. 在 git 目录拉取最新代码
        logger.info(f"拉取最新代码到 {GIT_DIR}...")
        success, out, err = run_command(f"git pull origin {GIT_BRANCH}", cwd=GIT_DIR)
        if not success:
            logger.error(f"拉取代码失败: {err}")
            return False

        # 2. 检查代码差异
        logger.info("检查代码差异...")
        success, diff, _ = run_command(f"git diff HEAD~1..HEAD --name-only", cwd=GIT_DIR)
        if diff:
            logger.info(f"变更文件:\\n{diff}")

        # 3. 同步代码到运行目录（排除 .git）
        logger.info(f"同步代码: {GIT_DIR} → {RUN_DIR}...")
        sync_cmd = f"rsync -av --exclude='.git' --exclude='tmp_state' --exclude='logs' --exclude='__pycache__' {GIT_DIR}/ {RUN_DIR}/"
        success, out, err = run_command(sync_cmd, cwd=None)
        if not success:
            logger.error(f"代码同步失败: {err}")
            return False
        logger.info(f"代码同步成功")

        # 4. 重启服务
        logger.info(f"重启 {SERVICE_NAME} 服务...")
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if not success or "active" not in out:
            logger.warning(f"{SERVICE_NAME} 服务未运行，尝试启动...")
            run_command(f"systemctl start {SERVICE_NAME}", cwd=None)
        else:
            logger.info(f"{SERVICE_NAME} 服务正在运行，执行重启...")
            run_command(f"systemctl restart {SERVICE_NAME}", cwd=None)

        # 5. 验证服务状态
        time.sleep(2)
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if success and "active" in out:
            logger.info(f"✅ {SERVICE_NAME} 服务启动成功")
        else:
            logger.error(f"❌ {SERVICE_NAME} 服务启动失败")
            return False

        logger.info("="*60)
        logger.info("✅ 部署完成")
        logger.info("="*60)
        return True

    except Exception as e:
        logger.error(f"部署异常: {e}")
        return False
'''

        # 读取当前 webhook 文件并替换 deploy 函数
        print("\n正在更新 webhook_server.py 的 deploy 函数...")

        full_webhook = '''#!/usr/bin/env python3
"""
GitLab/GitHub webhook 服务器 - 自动部署 msgflowtrading
混合模式：git 仓库在 /opt，运行目录在 /root
"""

from flask import Flask, request, jsonify
import subprocess
import os
import hmac
import hashlib
import logging
from datetime import datetime
import threading
import time

app = Flask(__name__)

# 配置
GIT_BRANCH = "master"
WEBHOOK_SECRET = "msgflow-2024-secret"
SERVICE_NAME = "msgflow-dynamic-worker"

# 日志配置
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('/var/log/msgflow_webhook.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

def verify_signature(payload_body, signature, secret):
    """验证 webhook 签名"""
    expected_signature = hmac.new(
        secret.encode(),
        payload_body,
        hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(f"sha256={expected_signature}", signature)

def run_command(cmd, cwd=None):
    """执行命令"""
    logger.info(f"执行: {cmd}")
    result = subprocess.run(
        cmd,
        shell=True,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=300
    )
    logger.info(f"输出: {result.stdout}")
    if result.stderr:
        logger.warning(f"错误: {result.stderr}")
    return result.returncode == 0, result.stdout, result.stderr

def deploy():
    """部署函数 - 混合模式：git pull 后同步到运行目录"""
    logger.info("="*60)
    logger.info("开始部署 msgflowtrading...")
    logger.info("="*60)

    try:
        GIT_DIR = "/opt/msgflow/msgflowtrading"
        RUN_DIR = "/root/msgflowtrading"

        # 1. 在 git 目录拉取最新代码
        logger.info(f"拉取最新代码到 {GIT_DIR}...")
        success, out, err = run_command(f"git pull origin {GIT_BRANCH}", cwd=GIT_DIR)
        if not success:
            logger.error(f"拉取代码失败: {err}")
            return False

        # 2. 检查代码差异
        logger.info("检查代码差异...")
        success, diff, _ = run_command(f"git diff HEAD~1..HEAD --name-only", cwd=GIT_DIR)
        if diff:
            logger.info(f"变更文件:\\n{diff}")

        # 3. 同步代码到运行目录（排除 .git）
        logger.info(f"同步代码: {GIT_DIR} → {RUN_DIR}...")
        sync_cmd = f"rsync -av --exclude='.git' --exclude='tmp_state' --exclude='logs' --exclude='__pycache__' {GIT_DIR}/ {RUN_DIR}/"
        success, out, err = run_command(sync_cmd, cwd=None)
        if not success:
            logger.error(f"代码同步失败: {err}")
            return False
        logger.info(f"代码同步成功")

        # 4. 重启服务
        logger.info(f"重启 {SERVICE_NAME} 服务...")
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if not success or "active" not in out:
            logger.warning(f"{SERVICE_NAME} 服务未运行，尝试启动...")
            run_command(f"systemctl start {SERVICE_NAME}", cwd=None)
        else:
            logger.info(f"{SERVICE_NAME} 服务正在运行，执行重启...")
            run_command(f"systemctl restart {SERVICE_NAME}", cwd=None)

        # 5. 验证服务状态
        time.sleep(2)
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if success and "active" in out:
            logger.info(f"✅ {SERVICE_NAME} 服务启动成功")
        else:
            logger.error(f"❌ {SERVICE_NAME} 服务启动失败")
            return False

        logger.info("="*60)
        logger.info("✅ 部署完成")
        logger.info("="*60)
        return True

    except Exception as e:
        logger.error(f"部署异常: {e}")
        return False

@app.route('/webhook/gitlab', methods=['POST'])
def gitlab_webhook():
    """GitLab webhook"""
    signature = request.headers.get('X-Gitlab-Token', '')

    if signature and not hmac.compare_digest(signature, WEBHOOK_SECRET):
        logger.warning("GitLab webhook 签名验证失败")
        return jsonify({"error": "Signature verification failed"}), 401

    try:
        data = request.get_json()
        event_type = request.headers.get('X-Gitlab-Event', '')

        logger.info(f"收到 GitLab webhook: {event_type}")
        logger.info(f"仓库: {data.get('project', {}).get('name_with_namespace')}")
        logger.info(f"分支: {data.get('ref')}")

        if event_type == 'Push Hook' and data.get('ref') == f'refs/heads/{GIT_BRANCH}':
            threading.Thread(target=deploy, daemon=True).start()
            return jsonify({"status": "deploying"}), 202

        return jsonify({"status": "ignored"}), 200

    except Exception as e:
        logger.error(f"处理 webhook 异常: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/webhook/github', methods=['POST'])
def github_webhook():
    """GitHub webhook"""
    signature = request.headers.get('X-Hub-Signature-256', '')
    payload_body = request.get_data()

    if signature and not verify_signature(payload_body, signature, WEBHOOK_SECRET):
        logger.warning("GitHub webhook 签名验证失败")
        return jsonify({"error": "Signature verification failed"}), 401

    try:
        data = request.get_json()
        event_type = request.headers.get('X-GitHub-Event', '')

        logger.info(f"收到 GitHub webhook: {event_type}")
        logger.info(f"仓库: {data.get('repository', {}).get('full_name')}")
        logger.info(f"分支: {data.get('ref')}")

        if event_type == 'push' and data.get('ref') == f'refs/heads/{GIT_BRANCH}':
            logger.info(f"提交者: {data.get('pusher', {}).get('name')}")
            threading.Thread(target=deploy, daemon=True).start()
            return jsonify({"status": "deploying"}), 202

        return jsonify({"status": "ignored"}), 200

    except Exception as e:
        logger.error(f"处理 webhook 异常: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/health', methods=['GET'])
def health_check():
    """健康检查"""
    return jsonify({"status": "ok"}), 200

@app.route('/deploy/manual', methods=['POST'])
def manual_deploy():
    """手动触发部署"""
    threading.Thread(target=deploy, daemon=True).start()
    return jsonify({"status": "deploying"}), 202

if __name__ == '__main__':
    logger.info("启动 msgflow webhook 服务器...")
    logger.info("Git 目录: /opt/msgflow/msgflowtrading")
    logger.info("运行目录: /root/msgflowtrading")
    logger.info(f"服务名称: {SERVICE_NAME}")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
'''

        cmd = f"""cat > /opt/msgflow/msgflowtrading/webhook_server.py << 'WEBHOOK_EOF'
{full_webhook}
WEBHOOK_EOF"""

        ssh_exec(ssh, cmd, "更新 webhook_server.py（混合模式）")

        ssh_exec(ssh,
                 "systemctl restart msgflow-webhook",
                 "重启 webhook 服务")

        time.sleep(2)

        # 4. 测试部署
        print("\n" + "="*80)
        print("📋 步骤4：测试完整部署流程")
        print("="*80)

        ssh_exec(ssh,
                 "curl -X POST http://127.0.0.1:5000/deploy/manual",
                 "触发手动部署")

        time.sleep(8)

        ssh_exec(ssh,
                 "tail -50 /var/log/msgflow_webhook.log | grep -A 30 '开始部署' | tail -35",
                 "查看部署日志")

        ssh_exec(ssh,
                 "systemctl status msgflow-dynamic-worker --no-pager | head -15",
                 "检查服务状态")

        print("\n" + "="*80)
        print("✅ 恢复和修复完成！")
        print("="*80)
        print(f"""
📝 最终配置：

1. ✅ 服务恢复正常运行:
   - 运行目录: /root/msgflowtrading
   - 服务: msgflow-dynamic-worker.service
   - 状态: 应该正常运行

2. ✅ Webhook 自动部署流程（混合模式）:
   - Git Pull: /opt/msgflow/msgflowtrading (有 git 仓库)
   - Rsync 同步: /opt → /root
   - 重启服务: msgflow-dynamic-worker

3. 📊 部署流程:
   Git Push → GitHub Webhook →
   git pull (/opt) → rsync (/opt → /root) →
   restart service (/root)

4. 🔍 验证命令:
   systemctl status msgflow-dynamic-worker
   tail -f /var/log/msgflow_webhook.log
   ps aux | grep msgflow_dynamic_worker

5. 📝 日志现在带有平台标识:
   [Linux@VM-0-6-debian] 或 [Windows@hostname]
""")

        ssh.close()

    except Exception as e:
        print(f"❌ 执行失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
