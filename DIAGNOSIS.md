# msgflowtrading 诊断报告 (2026-10-16)

## 问题总结

### 1. CI/CD 自动部署状态 ✓

**状态**: 正常运行
- Webhook server: http://43.133.197.160:5000 返回 `{"status":"ok"}`
- 配置文件: `webhook_server.py` 监听 GitHub push 事件
- 部署路径: `/opt/msgflow/msgflowtrading`
- 最新部署版本: `fba94a83` (fix: 全面修复 PowerShell 依赖，支持 Linux 平台)

**工作流程**:
1. 本地 push → GitHub
2. GitHub webhook → `http://43.133.197.160:5000/webhook/github`
3. 服务器自动 `git pull` + 重启 msgflowtrading 服务

### 2. Ingest DB 去重逻辑 ✓

**当前实现** (msgFlowWeb/src/lib/ingest-service.ts):

```typescript
// Line 143: 使用 feishuMsgId 去重
uniqueMessages: Array.from(
  new Map(parsedMessages.map((msg) => [msg.feishuMsgId, msg])).values()
)
```

**数据库层去重** (通过 Prisma):
- `feishuMsgId` 字段有唯一约束
- INSERT 时如果已存在则 skip (skipCount++)
- 同一个 messageId 不会重复插入

**问题**: 
- 本地和服务器都会调用 ingest API
- 如果本地先 ingest，服务器后 ingest 会被 skip (正常)
- 如果服务器先 ingest，本地后 ingest 也会被 skip (正常)
- **去重机制已经完善**，基于 feishuMsgId 唯一性

### 3. Admin Add Channel 自动同步

**现状**:
- Web API 已有: `/api/admin/channels/sync` (GET)
- 返回所有 active channels 的 tasks 配置
- msgflowtrading 已有脚本: `sync_channels_from_web.py`

**问题**: 
- 服务器需要定期调用 sync API
- 建议使用 cron 每小时同步一次

### 4. 10/16 07:09 图片 OCR 失败 ❌

**需要检查的日志**:
```bash
ssh root@msgflow.vip 'journalctl -u msgflow-dynamic-worker --since "2026-10-16 07:00" --until "2026-10-16 07:20" | grep -E "(壹霆|cmqb1nnja000t9wilklpw15k4)"'
```

**可能原因**:
1. OCR consumer 未运行或卡死
2. 图片下载失败
3. OCR API quota 耗尽
4. 图片格式不支持

## 建议修复方案

### 方案 1: 添加定时同步 channel 配置

在服务器 crontab 中添加:
```bash
# 每小时从 Web 同步 channel 配置
0 * * * * cd /root/msgflowtrading && /usr/bin/python3 sync_channels_from_web.py >> /var/log/msgflow-sync.log 2>&1
```

### 方案 2: Admin add channel 后主动触发同步

修改 msgFlowWeb 的 `src/app/api/admin/channels/route.ts`:
- 在 createAdminChannel 成功后
- 调用服务器的 webhook 触发同步
- 或者通过 Redis pub/sub 通知 trading 进程

### 方案 3: 检查 OCR 失败原因

登录服务器查看详细日志:
```bash
ssh root@msgflow.vip
journalctl -u msgflow-dynamic-worker -f
tail -f /root/msgflowtrading/logs/ocr_queue_consumer_*.log
```

## 验证去重逻辑

测试步骤:
1. 本地运行 trading，ingest 一批消息
2. 服务器运行 trading，ingest 相同消息
3. 检查数据库，同一个 feishuMsgId 只有一条记录

预期结果: skipCount > 0，不会产生重复数据
