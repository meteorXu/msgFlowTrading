# 自动部署测试

这是一个测试文件，用于验证 GitHub Webhook 自动部署是否正常工作。

## 测试时间
2026-10-19 00:10:00

## 预期流程
1. Git push 到 master 分支
2. GitHub 触发 webhook
3. 服务器 git pull 最新代码
4. Rsync 同步代码
5. 重启 msgflow-dynamic-worker 服务
6. 日志显示平台标识

## 验证点
- [ ] Webhook 日志显示收到推送事件
- [ ] Git pull 成功
- [ ] Rsync 同步成功
- [ ] 服务重启成功
- [ ] 日志带有 [Linux@VM-0-6-debian] 标识
