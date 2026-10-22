#!/usr/bin/env python3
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

# 配置
SERVER_PATH = "/app/msgflowtrading"
GIT_BRANCH = "master"
WEBHOOK_SECRET = "msgflow-2024-secret"  # 需要与 Git 平台设置的 secret 一致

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
    """Run the canonical full-stop/full-start deployment."""
    logger.info("=" * 60)
    logger.info("开始部署 msgflowtrading...")
    deploy_script = os.path.join(SERVER_PATH, "deploy", "trading-deploy.sh")
    if not os.path.isfile(deploy_script):
        logger.error("部署脚本不存在: %s", deploy_script)
        return False
    success, out, err = run_command(deploy_script, cwd=SERVER_PATH)
    if not success:
        logger.error("部署失败: %s", err)
        return False
    logger.info("部署完成: %s", out)
    return True
@app.route('/webhook/gitlab', methods=['POST'])
def gitlab_webhook():
    """GitLab webhook"""
    signature = request.headers.get('X-Gitlab-Token', '')

    # 验证签名（如果设置了 webhook token）
    if signature and not hmac.compare_digest(signature, WEBHOOK_SECRET):
        logger.warning("GitLab webhook 签名验证失败")
        return jsonify({"error": "Signature verification failed"}), 401

    try:
        data = request.get_json()
        event_type = request.headers.get('X-Gitlab-Event', '')

        logger.info(f"收到 GitLab webhook: {event_type}")
        logger.info(f"仓库: {data.get('project', {}).get('name_with_namespace')}")
        logger.info(f"分支: {data.get('ref')}")

        # 只处理 push 事件且是 master 分支
        if event_type == 'Push Hook' and data.get('ref') == f'refs/heads/{GIT_BRANCH}':
            # 后台运行部署（避免超时）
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

    # 验证签名
    if signature and not verify_signature(payload_body, signature, WEBHOOK_SECRET):
        logger.warning("GitHub webhook 签名验证失败")
        return jsonify({"error": "Signature verification failed"}), 401

    try:
        data = request.get_json()
        event_type = request.headers.get('X-GitHub-Event', '')

        logger.info(f"收到 GitHub webhook: {event_type}")
        logger.info(f"仓库: {data.get('repository', {}).get('full_name')}")
        logger.info(f"分支: {data.get('ref')}")

        # 只处理 push 事件且是 master 分支
        changed_paths = {
            path
            for commit in data.get('commits', [])
            for path in (
                (commit.get('added') or [])
                + (commit.get('modified') or [])
                + (commit.get('removed') or [])
            )
        }
        if event_type == 'push' and data.get('ref') == f'refs/heads/{GIT_BRANCH}' and changed_paths == {'sync_config.json'}:
            logger.info("sync_config-only push already applied locally; skipping service restart")
            return jsonify({"status": "config_applied_without_restart"}), 200

        if event_type == 'push' and data.get('ref') == f'refs/heads/{GIT_BRANCH}':
            logger.info("GitHub Actions owns Trading deployment; skipping legacy webhook deploy")
            return jsonify({"status": "handled_by_github_actions"}), 200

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

def run_sync_channels():
    """执行 channels 同步到 GitHub"""
    try:
        logger.info("="*60)
        logger.info("开始同步 channels 到 GitHub")
        logger.info("="*60)

        sync_script = os.path.join(SERVER_PATH, 'sync_channels_to_github.py')
        result = subprocess.run(
            ['python3', sync_script],
            cwd=SERVER_PATH,
            capture_output=True,
            text=True,
            timeout=120
        )

        if result.returncode == 0:
            logger.info("✅ Channels 同步成功")
            logger.info(result.stdout)
        else:
            logger.error(f"❌ Channels 同步失败: {result.stderr}")

    except subprocess.TimeoutExpired:
        logger.error("❌ Channels 同步超时（>120秒）")
    except Exception as e:
        logger.error(f"❌ Channels 同步异常: {e}")

@app.route('/sync-channels', methods=['POST'])
def sync_channels():
    """接收 Web Admin 的 channels 变更通知，同步到 GitHub"""
    try:
        # 验证 token
        token = request.headers.get('X-Sync-Token')
        expected_token = os.environ.get('SYNC_TOKEN', 'msgflow-sync-2024')

        if token != expected_token:
            logger.warning(f"Channels 同步请求 token 验证失败")
            return jsonify({"error": "Unauthorized"}), 401

        logger.info("收到 channels 同步请求")

        # 后台执行同步（不阻塞响应）
        threading.Thread(target=run_sync_channels, daemon=True).start()

        return jsonify({"status": "syncing"}), 202

    except Exception as e:
        logger.error(f"处理 channels 同步请求异常: {e}")
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    logger.info("启动 msgflow webhook 服务器...")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
