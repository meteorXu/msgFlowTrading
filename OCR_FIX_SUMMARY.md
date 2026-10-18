# OCR 修复记录

## 问题分析

**根本原因**：服务器上 worker 运行在 `/root/msgflowtrading`，但 webhook CI/CD 更新的是 `/opt/msgflow/msgflowtrading`，两个目录没有同步。

### 具体问题链条
1. Git push 触发 webhook → 更新 `/opt/msgflow/msgflowtrading`
2. Worker 服务配置 `WorkingDirectory=/root/msgflowtrading`
3. `/root/msgflowtrading` 不是 git 仓库，代码未更新
4. 服务器运行的是旧代码，仍然使用 PowerShell 调用 lark-cli
5. Linux 上 PowerShell 不存在 → OCR 下载图片失败

### 批次日志特征
- `fetched=43 ingested=30` 消息正常入库
- `ocr_success=0 ocr_failed=0` OCR 完全无活动
- OCR consumer 进程存在但空闲
- 没有 PowerShell 错误日志（因为旧代码错误已被掩盖）

## 修复操作

**时间**：2026-10-16 01:14-01:17

**步骤**：
1. 发现 `/opt/msgflow/msgflowtrading` 有最新代码（commit fba94a8）
2. Worker 实际运行在 `/root/msgflowtrading`（旧代码）
3. 使用 rsync 同步代码：`rsync -av --delete /opt/msgflow/msgflowtrading/ /root/msgflowtrading/ --exclude tmp_state --exclude .git`
4. 上传缺失的 `msgflow_dynamic_worker.py`
5. 重启服务：`systemctl restart msgflow-dynamic-worker`

**验证**：
- 服务状态：active
- 代码版本：已包含 `IS_WINDOWS` 跨平台修复
- 进程正常：worker 进程运行中

## 待验证

需要等待有带图片的新消息出现时验证：
1. 图片下载是否成功（不再报 PowerShell 错误）
2. OCR 队列是否正常创建
3. OCR consumer 是否正常处理
4. 批次摘要显示 `ocr_success > 0`

**测试消息参考**：
- 壹霆频道 10/15 21:36 的消息带图片
- URL: https://msgflow.vip/zhibojian?channelId=cmqb1nnja000t9wilklpw15k4

## 长期修复

**需要修复 CI/CD 流程**，确保 webhook 更新后同步到实际运行目录：

```bash
# webhook_server.py 应该在 git pull 后执行：
rsync -av --delete /opt/msgflow/msgflowtrading/ /root/msgflowtrading/ --exclude tmp_state --exclude .git
systemctl restart msgflow-dynamic-worker
```

或者修改 systemd 服务配置，直接运行 `/opt/msgflow/msgflowtrading` 下的代码。

## 相关文件

- `SERVER_CONFIG.md` - 服务器配置信息
- `OCR_SERVER_STATUS.txt` - 修复前的 OCR 状态
- `SERVER_DEPLOY_PATH.txt` - 部署路径问题发现
- `TRADING_INGEST_CODE.txt` - Trading ingest 代码检查
