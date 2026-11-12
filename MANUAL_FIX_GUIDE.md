# 🔧 服务器手动修复指南

## 立即执行的修复步骤

请在服务器 43.133.197.160 上依次执行以下命令：

### 步骤 1: 清理旧的 OCR 文件
```bash
# SSH 登录服务器
ssh root@43.133.197.160

# 清理所有旧的 outbox 文件和锁文件
rm -f /root/msgflowtrading/tmp_state/*_ocr_*outbox*.json
rm -f /root/msgflowtrading/tmp_state/*ocr*lease*.json

# 验证清理结果
ls /root/msgflowtrading/tmp_state/*ocr* 2>/dev/null
# 应该只看到 ocr_failed_outbox 文件，没有 ocr_retry_outbox
```

### 步骤 2: 同步最新代码
```bash
cd /opt/msgflow/msgflowtrading
git pull origin master

# 同步到运行目录
rsync -av --exclude='.git' /opt/msgflow/msgflowtrading/ /root/msgflowtrading/

# 验证迁移脚本已更新
grep "feishuMsgId" /root/msgflowtrading/migrate_pending_ocr_to_outbox.py
# 应该看到：'messageId': row['feishuMsgId'],
```

### 步骤 3: 重新运行迁移脚本
```bash
cd /root/msgflowtrading
python3 migrate_pending_ocr_to_outbox.py

# 输出应该显示：
# ✅ Found 8047 pending OCR images
# ✅ Grouped into 34 channels
# ✅ Successfully queued: 8047
```

### 步骤 4: 验证 messageId 格式
```bash
# 查看一个 outbox 文件示例
find /root/msgflowtrading/tmp_state -name "*ocr_retry_outbox*" -type f | head -1 | xargs head -10

# 应该看到 "messageId": "om_xxx..." (以 om_ 开头)
# 而不是 "messageId": "cmv9..." (这是错误的)
```

### 步骤 5: 重启服务
```bash
systemctl restart msgflow-dynamic-worker

# 等待 10 秒
sleep 10

# 检查服务状态
systemctl status msgflow-dynamic-worker --no-pager | head -20

# 检查 OCR consumer 进程
ps aux | grep ocr_queue_consumer | grep -v grep
# 应该看到 3 个 OCR consumer 进程
```

### 步骤 6: 监控 OCR 处理（等待 1-2 分钟）
```bash
# 等待 60 秒让 OCR 开始处理
sleep 60

# 查看 OCR 下载日志
tail -100 /root/msgflowtrading/logs/ocr_queue_consumer_*.log | grep download | tail -20

# 应该看到 SUCCESS 而不是 FAILED
# 例如：[OCR][download] SUCCESS image_key=img_v3_xxx...
```

### 步骤 7: 检查处理结果
```bash
# 查看批次摘要
journalctl -u msgflow-dynamic-worker --since "1 minute ago" --no-pager | grep BATCH_SUMMARY | tail -2

# 应该看到 ocr_success > 0
# 例如：ocr_success=10 ocr_failed=0
```

### 步骤 8: 检查数据库状态变化
```bash
# 查看 OCR 状态统计
docker exec msgflow-postgres psql -U msgflow -d msgflow -c "
SELECT 
  \"ocrStatus\",
  COUNT(*) as count
FROM \"MessageImage\"
GROUP BY \"ocrStatus\"
ORDER BY count DESC;
"

# pending 数量应该开始减少
# success 数量应该开始增加
```

---

## 消息内容问题修复

### 步骤 1: 查找消息解析代码问题
```bash
# 搜索硬编码的默认文本
grep -rn "请升级至最新版本客户端" /root/msgflowtrading/*.py

# 查看消息内容解析逻辑
grep -B 5 -A 10 "content.*=" /root/msgflowtrading/worker_message_pipeline.py
grep -B 5 -A 10 "content.*=" /root/msgflowtrading/msgflow_worker.py
```

### 步骤 2: 查看 worker_message_pipeline.py 源码
```bash
# 查看文件的消息解析部分
head -200 /root/msgflowtrading/worker_message_pipeline.py | tail -100
```

### 步骤 3: 检查无效消息
```bash
# 查看当前无效消息数量
docker exec msgflow-postgres psql -U msgflow -d msgflow -c "
SELECT COUNT(*) 
FROM \"Message\" 
WHERE content = '请升级至最新版本客户端，以查看内容';
"

# 查看最近的无效消息
docker exec msgflow-postgres psql -U msgflow -d msgflow -c "
SELECT 
  \"feishuMsgId\",
  \"channelId\",
  \"createdAt\"
FROM \"Message\"
WHERE content = '请升级至最新版本客户端，以查看内容'
ORDER BY \"createdAt\" DESC
LIMIT 5;
"
```

---

## 验证清单

### OCR 修复验证
- [ ] outbox 文件中的 messageId 以 `om_` 开头
- [ ] OCR consumer 进程正在运行（3个）
- [ ] OCR 下载日志显示 SUCCESS
- [ ] 批次摘要显示 `ocr_success > 0`
- [ ] 数据库中 pending 数量开始减少

### 消息内容验证
- [ ] 找到了硬编码的默认文本位置
- [ ] 理解了消息解析逻辑
- [ ] 识别了需要修复的代码
- [ ] 新拉取的消息内容完整

---

## 预期结果

### OCR 方面
- ✅ 所有下载使用正确的 `om_` 开头的 messageId
- ✅ OCR 下载成功率 > 90%
- ✅ 每分钟处理 10-50 张图片
- ✅ pending 从 8,047 逐渐减少

### 消息内容方面
- ✅ 找到并理解问题根源
- ✅ 准备修复方案
- ✅ 部署修复
- ✅ 验证新消息内容完整

---

## 如果遇到问题

### OCR 下载仍然失败
```bash
# 检查 outbox 文件格式
cat /root/msgflowtrading/tmp_state/*ocr_retry_outbox*.json | head -20

# 手动测试一个下载
lark-cli im +messages-resources-download \
  --message-id "om_xxx..." \
  --file-key "img_v3_xxx..." \
  --type image \
  --output "/tmp/test.png"
```

### OCR consumer 没有启动
```bash
# 检查锁文件
ls -lh /root/msgflowtrading/tmp_state/*lease*

# 手动启动一次
cd /root/msgflowtrading
python3 ocr_queue_consumer.py --once
```

---

## 完成后通知我

请执行完这些步骤后，把以下信息发给我：

1. 步骤 7 的批次摘要输出（ocr_success 数值）
2. 步骤 8 的数据库统计（pending/success 数量）
3. 步骤 2（消息内容问题）的搜索结果

这样我就可以继续分析并修复剩余问题。
