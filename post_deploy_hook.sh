#!/bin/bash
# post_deploy_hook.sh - 自动在部署后执行
# 这个脚本会在 webhook 部署完成后自动运行

echo "=== Post-Deploy Hook: OCR Fix ==="

# 检查是否需要安装 OCR 依赖
if ! python3 -c "from PIL import Image" 2>/dev/null; then
    echo "Installing Pillow and OpenCV..."
    pip3 install Pillow opencv-python-headless

    # 验证安装
    python3 -c "from PIL import Image; import cv2; print(f'✅ Pillow: {Image.__version__}, OpenCV: {cv2.__version__}')"

    # 重启服务
    echo "Restarting service..."
    systemctl restart msgflow-dynamic-worker

    echo "✅ OCR dependencies installed and service restarted"
else
    echo "✅ OCR dependencies already installed"
fi
