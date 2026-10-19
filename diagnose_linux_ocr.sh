#!/bin/bash
# 服务器 Linux OCR 问题诊断和修复脚本

echo "=================================================="
echo "OCR Linux 适配诊断和修复"
echo "=================================================="

echo ""
echo "步骤 1: 检查 Python 环境"
echo "----------------------------------------"
python3 --version
which python3

echo ""
echo "步骤 2: 检查当前已安装的依赖"
echo "----------------------------------------"
pip3 list | grep -E "Pillow|opencv|PIL"

echo ""
echo "步骤 3: 测试导入 Pillow"
echo "----------------------------------------"
python3 -c "
try:
    from PIL import Image
    print('✅ Pillow 可以导入')
    print(f'   版本: {Image.__version__}')
except ImportError as e:
    print(f'❌ Pillow 导入失败: {e}')
"

echo ""
echo "步骤 4: 测试导入 cv2"
echo "----------------------------------------"
python3 -c "
try:
    import cv2
    print('✅ OpenCV 可以导入')
    print(f'   版本: {cv2.__version__}')
except ImportError as e:
    print(f'❌ OpenCV 导入失败: {e}')
"

echo ""
echo "步骤 5: 测试 image_compress_crossplatform"
echo "----------------------------------------"
cd /root/msgflowtrading
python3 -c "
try:
    from image_compress_crossplatform import compress_image
    print('✅ image_compress_crossplatform 可以导入')
except ImportError as e:
    print(f'❌ image_compress_crossplatform 导入失败: {e}')
"

echo ""
echo "步骤 6: 检查 ocr_image_pipeline.py 中的 HAS_PILLOW"
echo "----------------------------------------"
cd /root/msgflowtrading
python3 -c "
import sys
IS_WINDOWS = sys.platform == 'win32'
print(f'IS_WINDOWS: {IS_WINDOWS}')

try:
    from image_compress_crossplatform import compress_image
    HAS_PILLOW = True
    print('HAS_PILLOW: True')
except ImportError as e:
    HAS_PILLOW = False
    print(f'HAS_PILLOW: False (原因: {e})')
"

echo ""
echo "步骤 7: 如果缺少库，执行安装"
echo "----------------------------------------"
read -p "是否需要安装 Pillow 和 OpenCV? (y/n): " answer
if [ "$answer" = "y" ]; then
    echo "正在安装..."
    pip3 install Pillow opencv-python-headless

    echo ""
    echo "验证安装..."
    python3 -c "from PIL import Image; print(f'Pillow: {Image.__version__}')"
    python3 -c "import cv2; print(f'OpenCV: {cv2.__version__}')"
fi

echo ""
echo "步骤 8: 重启服务并验证"
echo "----------------------------------------"
read -p "是否重启 msgflow-dynamic-worker 服务? (y/n): " restart
if [ "$restart" = "y" ]; then
    systemctl restart msgflow-dynamic-worker
    echo "服务已重启，等待 30 秒..."
    sleep 30

    echo ""
    echo "检查 OCR 日志（查看是否还有 Pillow not available）："
    tail -30 /root/msgflowtrading/logs/ocr_queue_consumer_*.log | grep -E "Pillow|compress"

    echo ""
    echo "检查 OCR 成功率："
    journalctl -u msgflow-dynamic-worker --since "1 minute ago" --no-pager | grep ocr_success | tail -3
fi

echo ""
echo "=================================================="
echo "诊断完成"
echo "=================================================="
