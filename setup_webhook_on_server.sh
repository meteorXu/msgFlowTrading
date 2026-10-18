#!/bin/bash
# 在腾讯云服务器上运行此脚本设置 webhook CI/CD

set -e

echo "=========================================="
echo "设置 msgflowtrading CI/CD webhook"
echo "=========================================="

# 变量
SERVER_PATH="/opt/msgflow/msgflowtrading"
WEBHOOK_USER="msgflow"
WEBHOOK_PORT=5000

# 1. 安装 Flask
echo ""
echo "安装 Flask..."
/usr/bin/python3 -m pip install flask gunicorn -i https://pypi.tuna.tsinghua.edu.cn/simple

# 2. 创建 webhook 用户（可选）
echo ""
echo "创建 webhook 服务用户..."
if ! id "$WEBHOOK_USER" &>/dev/null; then
    useradd -r -s /bin/bash "$WEBHOOK_USER"
    echo "✓ 用户已创建"
else
    echo "✓ 用户已存在"
fi

# 3. 上传 webhook 服务器
echo ""
echo "webhook 服务器已上传到: $SERVER_PATH/webhook_server.py"

# 4. 创建 systemd 服务文件
echo ""
echo "创建 systemd 服务文件..."
cat > /etc/systemd/system/msgflow-webhook.service << 'EOF'
[Unit]
Description=msgFlow Webhook Service
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/msgflow/msgflowtrading
ExecStart=/usr/bin/python3 /opt/msgflow/msgflowtrading/webhook_server.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# 5. 启动 webhook 服务
echo ""
echo "启动 webhook 服务..."
systemctl daemon-reload
systemctl enable msgflow-webhook.service
systemctl start msgflow-webhook.service

# 6. 等待服务启动
sleep 2

# 7. 检查服务状态
echo ""
echo "检查服务状态..."
systemctl status msgflow-webhook.service --no-pager

# 8. 测试 webhook
echo ""
echo "测试 webhook 健康检查..."
if curl -s http://localhost:5000/health | grep -q '"status":"ok"'; then
    echo "✓ Webhook 服务运行正常"
else
    echo "✗ Webhook 服务可能有问题"
fi

# 9. 显示配置信息
echo ""
echo "=========================================="
echo "✅ CI/CD webhook 配置完成"
echo "=========================================="
echo ""
echo "webhook 监听地址:"
echo "  GitLab: http://43.133.197.160:5000/webhook/gitlab"
echo "  GitHub: http://43.133.197.160:5000/webhook/github"
echo ""
echo "webhook secret: msgflow-2024-secret"
echo ""
echo "查看日志:"
echo "  journalctl -u msgflow-webhook.service -f"
echo ""
echo "手动触发部署:"
echo "  curl -X POST http://43.133.197.160:5000/deploy/manual"
echo ""
