#!/bin/bash
# 完成 msgflowtrading 推送和部署的命令

echo "=== 推送 msgflowtrading 到 GitHub ==="
cd D:/msgflow/msgflowtrading
git push origin master

if [ $? -eq 0 ]; then
    echo "✅ msgflowtrading 推送成功"
    echo ""
    echo "=== 下一步操作 ==="
    echo "1. 配置 GitHub Secrets (参考 docs/github-actions-setup.md)"
    echo "   - https://github.com/meteorXu/msgFlowWeb/settings/secrets/actions"
    echo "   - https://github.com/meteorXu/msgFlowTrading/settings/secrets/actions"
    echo ""
    echo "2. 部署到生产环境："
    echo "   方式 1: 推送代码后 GitHub Actions 自动部署"
    echo "   方式 2: python D:/msgflow/deploy.py"
    echo ""
    echo "3. 验证功能："
    echo "   访问 https://www.msgflow.vip/admin/ocr"
else
    echo "❌ 推送失败，请检查网络连接"
    exit 1
fi
