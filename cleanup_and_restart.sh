#!/bin/bash
################################################################################
# Cleanup and Restart Script
# Purpose: Clean Python cache, sync code, and restart services
################################################################################

set -e

echo "================================================================================"
echo "清理和重启服务"
echo "================================================================================"

# 1. 清理 Python 缓存
echo ""
echo "1️⃣ 清理 Python 缓存..."
cd /root/msgflowtrading
find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
find . -name "*.pyc" -delete 2>/dev/null || true
echo "✅ Python 缓存已清理"

# 2. 同步代码
echo ""
echo "2️⃣ 从 /opt 同步最新代码..."
rsync -av --delete \
    --exclude=".git" \
    --exclude="logs" \
    --exclude="tmp_state" \
    --exclude="*.pyc" \
    --exclude="__pycache__" \
    /opt/msgflow/msgflowtrading/ /root/msgflowtrading/
echo "✅ 代码已同步"

# 3. 再次清理缓存（确保同步后的代码没有旧缓存）
echo ""
echo "3️⃣ 再次清理 Python 缓存..."
find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
find . -name "*.pyc" -delete 2>/dev/null || true
echo "✅ 缓存已清理"

# 4. 停止所有 OCR consumer（避免旧进程）
echo ""
echo "4️⃣ 停止所有旧的 OCR consumer 进程..."
pkill -f ocr_queue_consumer || true
sleep 2
echo "✅ 旧进程已停止"

# 5. 重启主服务
echo ""
echo "5️⃣ 重启 msgflow-dynamic-worker 服务..."
systemctl restart msgflow-dynamic-worker
sleep 5
echo "✅ 服务已重启"

# 6. 验证服务状态
echo ""
echo "6️⃣ 验证服务状态..."
systemctl is-active msgflow-dynamic-worker && echo "✅ 服务运行中" || echo "❌ 服务未运行"

# 7. 检查进程
echo ""
echo "7️⃣ 检查进程:"
echo "主进程:"
ps aux | grep msgflow_dynamic_worker | grep -v grep || echo "  ⚠️ 主进程未找到"
echo ""
echo "OCR consumer:"
ps aux | grep ocr_queue_consumer | grep -v grep || echo "  ⚠️ OCR consumer 未找到"

# 8. 检查新日志代码
echo ""
echo "8️⃣ 验证新日志代码:"
if grep -q "\[OCR\]\[download\]\[START\]" /root/msgflowtrading/ocr_image_pipeline.py; then
    echo "✅ 新日志代码已生效"
else
    echo "❌ 新日志代码未找到"
fi

echo ""
echo "================================================================================"
echo "清理和重启完成"
echo "================================================================================"
