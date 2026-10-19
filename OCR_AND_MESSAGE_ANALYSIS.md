# OCR 和飞书消息问题完整分析

## 🔴 问题 1: OCR 不处理待处理图片（7,859 张）

### 现状
- ✅ OCR consumers 进程在运行（2-3个）
- ✅ 代码已更新（使用 /tmp 目录）
- ✅ 手动测试下载成功
- ❌ 但没有任何 OCR 处理活动
- ❌ pending 数量不变：7,859 张

### 关键发现
1. **OCR consumer 日志为空** - 没有任何处理活动的日志
2. **数据库有待处理图片** - 可以查询到 pending 状态的图片
3. **OCR consumer 进程存在** - 但似乎没有执行任何操作

### 可能的根本原因

#### 原因 1: OCR consumer 的查询逻辑问题
OCR consumer 可能没有正确查询数据库中的 pending 图片。需要检查：
- `ocr_queue_consumer.py` 的查询逻辑
- 是否有条件过滤掉了这些图片
- 查询间隔是否太长

#### 原因 2: 环境变量或配置问题
OCR consumer 可能需要特定的环境变量才能工作，例如：
- `OCR_ENABLED=true`
- `OCR_QUEUE_CONSUMER_COUNT=3`
- 数据库连接配置

#### 原因 3: OCR consumer 启动但立即退出
进程显示在运行，但实际上可能：
- 启动后发现另一个实例的锁，然后退出
- 遇到错误后静默退出
- 进入等待状态但没有实际工作

### 建议的解决步骤

#### 步骤 1: 检查 OCR consumer 源码
```bash
# 查看 OCR consumer 的主循环
cat /root/msgflowtrading/ocr_queue_consumer.py
```

#### 步骤 2: 手动运行一次看详细输出
```bash
cd /root/msgflowtrading
python3 ocr_queue_consumer.py
```

#### 步骤 3: 检查环境变量配置
```bash
cat /etc/systemd/system/msgflow-dynamic-worker.service.d/env.conf
```

#### 步骤 4: 查看服务启动日志
```bash
journalctl -u msgflow-dynamic-worker -n 100 | grep -i ocr
```

---

## 🔴 问题 2: 飞书新消息类型 "请升级至最新版本客户端"

### 现状
数据库中有大量消息显示为：`"请升级至最新版本客户端，以查看内容"`

### 关键发现

从 `+messages-mget` 的完整响应可以看到：

```json
{
  "content": "【群主】当前版本不支持展示该内容，请升级至最新版本。\n--------\n星迷娱乐：我理财就敖子和家玮这样 #敖瑞鹏 #张凌赫 #理财小白 #万万没想到 #娱乐圈\nhttps://support.weixin.qq.com/security/readtemplate?t=w_security_center_website/upgrade",
  "msg_type": "text",
  "sender": {
    "sender_type": "app",
    "name": "自定义机器人"
  }
}
```

**关键发现：**
1. ✅ API 可以获取完整内容！
2. ✅ 实际内容是完整的，不是"请升级客户端"
3. ❌ 但数据库中只存储了"请升级至最新版本客户端，以查看内容"

### 根本原因

**这不是飞书 API 权限问题，而是消息解析逻辑问题！**

`msgflowtrading.py` 在解析消息时可能：
1. 只提取了 content 的前 17 个字符
2. 或者使用了错误的字段
3. 或者在某些条件下回退到默认文本

### 需要的飞书应用权限（完整清单）

虽然这次不是权限问题，但为了完整性，这里列出需要的权限：

#### 必需权限（已有）：
- ✅ `im:message` - 获取消息内容
- ✅ `im:message:group_at_msg` - 获取群组消息
- ✅ `im:resource` - 下载图片/文件资源

#### 可能需要的额外权限：
- `im:message:interaction` - 如果消息包含互动元素
- `im:message.group_msg` - 群组消息详细权限
- `im:message.p2p_msg` - 私聊消息权限
- `im:chat` - 获取会话信息
- `im:chat:readonly` - 只读访问会话

#### 富文本和特殊消息类型权限：
- `im:message.rich_text` - 富文本消息
- `im:message.interactive` - 互动消息
- `im:message.card` - 消息卡片
- `im:message.system` - 系统消息

### 解决方案

#### 立即修复：检查并修复消息解析逻辑

需要检查 `msgflowtrading.py` 中处理消息内容的代码：

```python
# 可能的问题代码
content = message.get('content', '请升级至最新版本客户端，以查看内容')

# 应该改为
content = message.get('content', '')
# 或者确保完整提取 content 字段
```

#### 验证方法

1. **检查现有代码：**
```bash
grep -n "请升级至最新版本" /root/msgflowtrading/msgflowtrading.py
```

2. **查看消息解析逻辑：**
```bash
grep -A 20 "def.*parse.*message" /root/msgflowtrading/msgflowtrading.py
```

3. **对比 API 响应和数据库存储：**
- API 返回：完整内容
- 数据库存储：只有默认文本

---

## 📋 下一步行动计划

### 优先级 1: 修复消息解析（影响所有消息）
1. 检查 `msgflowtrading.py` 的消息解析逻辑
2. 找到"请升级至最新版本客户端"的硬编码位置
3. 修复为正确提取完整 content
4. 重新 ingest 受影响的消息

### 优先级 2: 修复 OCR consumer（影响 7,859 张图片）
1. 查看 `ocr_queue_consumer.py` 源码
2. 手动运行查看详细输出
3. 检查为什么没有处理活动
4. 修复并验证能够消化 pending 图片

### 优先级 3: 监控和验证
1. 确认消息完整内容正确存储
2. 确认 OCR pending 数量开始下降
3. 设置告警监控

---

## 🎯 预期结果

修复后：
1. ✅ 所有消息完整内容正确存储
2. ✅ OCR consumers 持续处理 pending 图片
3. ✅ pending 从 7,859 逐渐减少到 0
4. ✅ 新的图片消息自动 OCR

---

## 📞 需要的信息

要完成修复，需要查看：
1. `msgflowtrading.py` 的消息解析部分源码
2. `ocr_queue_consumer.py` 的主循环逻辑
3. 服务的环境变量配置

要我现在继续查看这些源码并修复吗？
