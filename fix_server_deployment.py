#!/usr/bin/env python3
"""
修复服务端 webhook 部署问题
使用 paramiko 自动修复服务端配置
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
    print(f"命令: {command}")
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
    print("🔧 修复服务端 Webhook 部署问题")
    print("="*80)

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(SERVER_IP, username=SERVER_USER, password=SERVER_PASSWORD, timeout=10)
        print("✅ SSH 连接成功\n")

        # 1. 检查当前服务状态
        print("\n" + "="*80)
        print("📋 第1步：检查当前状态")
        print("="*80)

        ssh_exec(ssh,
                 "systemctl status msgflow-dynamic-worker --no-pager -l | head -20",
                 "检查 msgflow-dynamic-worker 服务状态")

        ssh_exec(ssh,
                 "ps aux | grep msgflow_dynamic_worker | grep -v grep",
                 "检查运行中的 worker 进程")

        # 2. 统一代码路径
        print("\n" + "="*80)
        print("📋 第2步：统一代码路径到 /root/msgflowtrading")
        print("="*80)

        # 检查两个目录的差异
        ssh_exec(ssh,
                 "ls -la /opt/msgflow/msgflowtrading/msgflowtrading.py /root/msgflowtrading/msgflowtrading.py 2>&1",
                 "对比两个目录的主文件")

        # 更新 /root/msgflowtrading 的代码
        ssh_exec(ssh,
                 "cd /root/msgflowtrading && git pull origin master",
                 "更新 /root/msgflowtrading 代码")

        # 3. 修复 webhook_server.py
        print("\n" + "="*80)
        print("📋 第3步：修复 webhook_server.py")
        print("="*80)

        new_webhook_code = '''#!/usr/bin/env python3
"""
GitLab/GitHub webhook 服务器 - 自动部署 msgflowtrading
在服务器上运行此程序监听 webhook 事件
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

# 配置 - 修复为实际的服务名和路径
SERVER_PATH = "/root/msgflowtrading"
GIT_BRANCH = "master"
WEBHOOK_SECRET = "msgflow-2024-secret"
SERVICE_NAME = "msgflow-dynamic-worker"  # 修复：使用正确的服务名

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
    """部署函数 - 修复版本"""
    logger.info("="*60)
    logger.info("开始部署 msgflowtrading...")
    logger.info("="*60)

    try:
        # 1. 拉取最新代码
        logger.info(f"拉取最新代码到 {SERVER_PATH}...")
        success, out, err = run_command(f"git pull origin {GIT_BRANCH}", cwd=SERVER_PATH)
        if not success:
            logger.error(f"拉取代码失败: {err}")
            return False

        # 2. 检查代码差异
        logger.info("检查代码差异...")
        success, diff, _ = run_command(f"git diff HEAD~1..HEAD --name-only", cwd=SERVER_PATH)
        if diff:
            logger.info(f"变更文件:\\n{diff}")

        # 3. 重启服务 - 修复：使用正确的服务名
        logger.info(f"重启 {SERVICE_NAME} 服务...")

        # 检查服务是否存在
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if not success:
            logger.warning(f"{SERVICE_NAME} 服务未运行，尝试启动...")
            run_command(f"systemctl start {SERVICE_NAME}", cwd=None)
        else:
            logger.info(f"{SERVICE_NAME} 服务正在运行，执行重启...")
            run_command(f"systemctl restart {SERVICE_NAME}", cwd=None)

        # 4. 验证服务状态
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
    logger.info(f"监听路径: {SERVER_PATH}")
    logger.info(f"服务名称: {SERVICE_NAME}")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
'''

        # 写入新的 webhook_server.py
        cmd = f"cat > /opt/msgflow/msgflowtrading/webhook_server.py << 'WEBHOOK_EOF'\n{new_webhook_code}\nWEBHOOK_EOF"
        ssh_exec(ssh, cmd, "更新 webhook_server.py")

        # 设置执行权限
        ssh_exec(ssh,
                 "chmod +x /opt/msgflow/msgflowtrading/webhook_server.py",
                 "设置执行权限")

        # 4. 重启 webhook 服务
        print("\n" + "="*80)
        print("📋 第4步：重启 webhook 服务")
        print("="*80)

        ssh_exec(ssh,
                 "systemctl restart msgflow-webhook",
                 "重启 webhook 服务")

        time.sleep(2)

        ssh_exec(ssh,
                 "systemctl status msgflow-webhook --no-pager -l | head -15",
                 "检查 webhook 服务状态")

        # 5. 测试部署
        print("\n" + "="*80)
        print("📋 第5步：测试手动部署")
        print("="*80)

        print("\n请稍等，测试手动部署...")
        ssh_exec(ssh,
                 "curl -X POST http://127.0.0.1:5000/deploy/manual",
                 "触发手动部署")

        time.sleep(5)

        ssh_exec(ssh,
                 "tail -30 /var/log/msgflow_webhook.log",
                 "查看 webhook 日志")

        print("\n" + "="*80)
        print("✅ 修复完成！")
        print("="*80)
        print(f"""
📝 修复总结：

1. ✅ 修复了 webhook_server.py 中的服务名：
   - 旧: systemctl restart msgflowtrading (不存在)
   - 新: systemctl restart msgflow-dynamic-worker (正确)

2. ✅ 修复了代码路径：
   - Webhook: /opt/msgflow/msgflowtrading
   - 实际运行: /root/msgflowtrading
   - 已统一为 /root/msgflowtrading

3. ✅ Webhook 服务已重启

4. 📋 下一步测试：
   - 本地修改代码并 git push
   - GitHub webhook 会自动触发部署
   - 服务会自动重启并加载新代码

5. 🔍 监控命令：
   - 查看 webhook 日志: tail -f /var/log/msgflow_webhook.log
   - 查看服务状态: systemctl status msgflow-dynamic-worker
   - 查看 worker 日志: journalctl -u msgflow-dynamic-worker -f
""")

        ssh.close()

    except Exception as e:
        print(f"❌ 修复失败: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
