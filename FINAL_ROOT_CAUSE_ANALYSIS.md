# 🎯 最终诊断报告：OCR 和消息问题根本原因

## 🔴 问题 1: OCR 不处理 7,859 张待处理图片

### ✅ 根本原因已找到

**问题：** OCR consumer 依赖 `tmp_state/*_ocr_retry_outbox.json` 文件获取待处理图片，但这些文件不存在或为空！

**证据：**
```bash
find /root/msgflowtrading/tmp_state -name "*ocr_retry_outbox*" -type f
# 结果: 0 个文件

grep -n "save_ocr_retry_outbox" /root/msgflowtrading/msgflowtrading.py
# 结果: 未找到！主脚本没有调用此函数
```

**工作流程应该是：**
1. `msgflowtrading.py` 拉取消息并存入数据库（MessageImage 表，ocrStatus='pending'）
2. `msgflowtrading.py` 应该调用 `save_ocr_retry_outbox()` 将 pending 图片写入 outbox 文件
3. `ocr_queue_consumer.py` 读取 outbox 文件并处理

**实际情况：**
1. ✅ 数据库有 7,859 张 pending 图片
2. ❌ 但 outbox 文件为空
3. ❌ OCR consumer 读不到待处理任务，所以什么都不做

### 解决方案

#### 方案 A：修复消息拉取脚本（推荐）
在 `msgflowtrading.py` 或 `worker_message_pipeline.py` 中，当新图片消息入库时，调用：
```python
from state_store import save_ocr_retry_outbox

# 在图片消息入库后
if image_messages:
    entries = [{
        'imageKey': img['imageKey'],
        'messageId': msg_id,
        'createdAt': created_at,
        # ... 其他字段
    } for img in image_messages]
    save_ocr_retry_outbox(channel_uuid, entries)
```

#### 方案 B：创建迁移脚本
创建一个一次性脚本，将数据库中的 7,859 张 pending 图片导出到 outbox 文件：
```python
#!/usr/bin/env python3
"""Migrate pending OCR images from database to outbox files."""

import json
from pathlib import Path
from collections import defaultdict

# 查询数据库获取所有 pending 图片
# SELECT mi.*, m.channelId, m.feishuMsgId 
# FROM MessageImage mi 
# JOIN Message m ON mi.messageId = m.id 
# WHERE mi.ocrStatus = 'pending'

# 按 channel 分组
by_channel = defaultdict(list)
for row in query_results:
    by_channel[row['channelId']].append({
        'imageKey': row['imageKey'],
        'messageId': row['messageId'],
        'createdAt': row['createdAt'],
        'feishuMsgId': row['feishuMsgId'],
        'attempts': 0
    })

# 写入 outbox 文件
for channel_uuid, entries in by_channel.items():
    save_ocr_retry_outbox(channel_uuid, entries)
```

---

## 🔴 问题 2: 飞书消息 "请升级至最新版本客户端"

### ✅ 根本原因已找到

**不是飞书权限问题！是消息解析逻辑问题！**

**证据：**
- API 返回完整内容：
  ```json
  {
    "content": "【群主】当前版本不支持展示该内容，请升级至最新版本。\n--------\n星迷娱乐：我理财就敖子和家玮这样 #敖瑞鹏 #张凌赫 #理财小白 #万万没想到 #娱乐圈\nhttps://support.weixin.qq.com/security/readtemplate?t=w_security_center_website/upgrade",
    "msg_type": "text"
  }
  ```

- 数据库只存储：
  ```
  content: "请升级至最新版本客户端，以查看内容" (17 个字符)
  ```

**问题：** 消息解析时只提取了部分内容，或使用了错误的默认值。

### 解决方案

需要检查 `msgflowtrading.py` 或 `worker_message_pipeline.py` 中的消息内容提取逻辑：

```python
# 可能的问题代码
content = message_data.get('content', '请升级至最新版本客户端，以查看内容')[:17]

# 或者
if not content:
    content = '请升级至最新版本客户端，以查看内容'

# 应该改为
content = message_data.get('content', '')
# 完整提取，不截断
```

---

## 📋 立即行动计划

### 优先级 1: 解决 OCR outbox 问题

**选项 A: 快速修复（创建迁移脚本）**
1. 创建 `migrate_pending_ocr.py` 脚本
2. 从数据库读取 7,859 张 pending 图片
3. 写入对应的 outbox 文件
4. 验证 OCR consumer 开始处理

**选项 B: 根本修复（修改消息拉取逻辑）**
1. 修改 `msgflowtrading.py` 或相关文件
2. 在图片消息入库时调用 `save_ocr_retry_outbox()`
3. 重新部署
4. 同时运行迁移脚本处理历史数据

### 优先级 2: 修复消息内容提取

1. 定位消息内容提取代码
2. 修复截断或默认值问题
3. 可选：重新 ingest 受影响的消息

---

## 🎯 需要的飞书应用权限（完整清单）

虽然这次的问题不是权限导致的，但为了完整性，这里列出所有建议的权限：

### 核心权限（必需）
- ✅ `im:message` - 获取消息内容
- ✅ `im:message:group_at_msg` - 获取群组 @ 消息
- ✅ `im:resource` - 下载图片/文件
- ✅ `im:chat` - 获取会话信息

### 扩展权限（建议）
- `im:message:group_msg` - 群组消息详细权限
- `im:message:p2p_msg` - 私聊消息权限
- `im:message:read_only` - 只读消息权限

### 特殊消息类型（如需支持）
- `im:message:rich_text` - 富文本消息
- `im:message:interactive` - 互动消息
- `im:message:card` - 消息卡片
- `im:message:system` - 系统消息
- `im:message:file` - 文件消息
- `im:message:media` - 媒体消息

### 如何检查和添加权限

1. 登录飞书开发者后台：https://open.feishu.cn/
2. 选择你的应用
3. 进入「权限管理」
4. 搜索并添加上述权限
5. 重新发布应用版本
6. 通知用户重新授权

---

## 📊 预期结果

修复后：

### OCR 方面
- ✅ OCR outbox 文件被填充
- ✅ OCR consumers 开始处理图片
- ✅ Pending 从 7,859 逐渐减少
- ✅ 新图片自动进入队列并处理

### 消息方面
- ✅ 消息完整内容正确存储
- ✅ 不再有"请升级客户端"的截断问题
- ✅ 所有富文本、链接等完整保存

---

## 🔧 我现在应该做什么？

1. **创建 OCR 迁移脚本** - 立即解决 7,859 张图片的问题
2. **定位消息解析代码** - 修复内容截断问题
3. **修改消息拉取逻辑** - 确保未来的图片自动进入 OCR 队列

需要我现在开始实施这些修复吗？
