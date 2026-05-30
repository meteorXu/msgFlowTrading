# msgFlowTrading

> 飞书群消息同步推送工具 / Feishu Group Message Sync & Push

**版本：v1.0.0**

---

## 功能概述

msgFlowTrading 从指定的飞书群拉取消息，解析富文本（含图片 OCR），通过 Webhook 卡片推送到目标接收端。支持断点续跑、多群聊管理、灵活的过滤规则和完整的 LLM/OCR 日志追踪。

---

## 核心功能

### 1. 飞书消息拉取（断点续跑）

- 调用飞书 `/open-apis/im/v1/messages` API，按时间范围正向翻页
- 支持 `init_time` 初始化起点：从指定时间开始拉取
- Cursor 机制：处理完每条消息后写入 `tmp_state/{chat_id}_cursor.txt`，格式为 `msg_id|create_time`（13位毫秒时间戳）
- 支持从 cursor 断点续接，下次启动不会重复拉取
- **防御性处理**：`create_time` 可能是字符串格式（如 `"2026-05-29 15:20"`）或数字时间戳，代码会自动识别并正确处理

### 2. 飞书富文本解析

- 解析 Feishu post 消息的 JSON body.content（支持三维数组结构）
- 提取纯文本段落、图片 image_key、超链接 href、分割线 hr
- 多 chat_id 场景：支持 per-chat 独立标签显示（卡片头部带群名称）

### 3. 图片 OCR 识别

- 并发下载图片（6 线程），超时 30s 自动跳过
- 调用 MiniMax VLM API 进行 OCR
- 自适应压缩：根据图片大小和类型自动选择压缩参数（文字截图 vs 照片/K线）
  - 文字图片质量 80%，其他图片质量 65%，最大尺寸 2048px
- 支持 Task 级独立日志：`logs/llm_task_N_YYYY-MM-DD.log` 和 `logs/ocr_task_N_YYYY-MM-DD.log`
- OCR 结果与文字段落按消息内顺序合并发送

### 4. 链接抓取

- **有道云笔记**：抓取 `share.note.youdao.com` 分享页面正文，按空行分段
- **docx 文件**：下载远程 docx 并解析正文段落
- 失败时保留原文链接，不丢失内容

### 5. 消息过滤

#### 5.1 全局关键词过滤（`global_filters.keywords`）

- 精确匹配 + 正则表达式支持（以 `^` `(` `[` 或 `\d` `\w` `\s` `\b` 开头判定为正则）
- 所有文本（包括 OCR 结果）在发送前经过关键词过滤

#### 5.2 URL 黑名单（`global_filters.url_patterns`）

- 检测消息中的 URL 是否命中黑名单域名
- 命中黑名单的消息直接丢弃，并推进 cursor（避免重复检测）

#### 5.3 内容前缀过滤（`filter_content`）

- 支持 Task 级配置，可以是字符串或字符串列表
- 消息文本必须以指定前缀开头才发送，否则丢弃

#### 5.4 pre_ocr 跳过（`pre_ocr`）

- 配置文本前缀，当消息文本以此前缀开头时，跳过 OCR 直接标记为 `[图片]`
- 适合某些群只需要文字不需要图片 OCR 的场景

### 6. 时间戳处理（skip_time_head）

- 自动检测消息文本是否已包含时间格式（如 `2026-05-29 15:24:42`）
- 如已包含时间戳，发送卡片时不再重复添加时间头部
- 匹配格式：`\b\d{4}-\d{2}-\d{2}[^\d]\d{2}:\d{2}(?::\d{2})?\b`

### 7. Webhook 卡片推送

- 飞书 interactive card 格式，支持超长消息自动分片（每片最多 30000 字符）
- 支持多个 webhook 目标同时推送
- 发送失败自动重试（最多 3 次），遇到飞书限流（code=43001）自动退避后重试
- 卡片头部：多 chat_id 时显示来源群名称；单 chat_id 时不显示

### 8. 多群聊支持

- 单个 Task 可配置多个 `chat_ids`
- 每个 chat_id 独立维护自己的 cursor，独立拉取消息
- 支持 per-chat 自定义群名称（`chat_group_name`），用于卡片头部标签

### 9. 全局 URL 去重

- 跨消息、跨 session 持久化去重集合（`tmp_state/{chat_id}_urls.txt`）
- 同一 URL 只在首次出现时发送，避免重复推送

### 10. LLM / OCR 日志

- 全局日志：`logs/llm_YYYY-MM-DD.log`、`logs/ocr_YYYY-MM-DD.log`
- Task 独立日志：`logs/llm_task_N_YYYY-MM-DD.log`、`logs/ocr_task_N_YYYY-MM-DD.log`
- 日志包含：调用时间、模型、响应耗时、Token 统计
- 每日调用次数统计：`logs/llm_call_count_YYYY-MM-DD.txt`

### 11. 错误通知

- Auth 过期：发送飞书消息通知用户重新登录（`lark-cli auth login`）
- API 错误 / Webhook 失败：发送通知，包含 msg_id 等关键信息
- 所有通知发送到配置文件中的 `notify_user_id`

### 12. Task Scheduler 调度

- PowerShell `msgflowtrading.ps1` 管理计划任务
- mf_01 每分钟:27 触发，mf_02 每分钟:57 触发，交替执行实现每 30s 刷新
- 全局互斥锁：`Global\msgflowtrading_singleton`，防止并发实例重复运行

### 13. 每日 init_time 重置

- `reset_init_time.ps1` 每天 01:00 执行
- 读取 `sync_config.json`，将所有 task 的 `init_time` 统一重置为当天 00:00:00

### 14. 图片压缩

- 使用 PowerShell + System.Drawing 执行本地压缩
- 根据图片类型（text/chart/photo）选择不同参数
- 仅对 >500KB 的图片进行压缩，避免无谓的性能损耗

### 15. 手机号脱敏

- 过滤以 1 开头的 11 位数字手机号，替换为 `****_mask****`

### 16. 短链接过滤

- 自动过滤常见短链接服务（curl.so, t.co, bit.ly, tinyurl.com, goo.gl）

---

## 目录结构

```
msgflowtrading/
├── msgflow_worker.py          # 主 worker，处理消息拉取、解析、推送
├── ocr_engine.py              # OCR 引擎，调用 MiniMax VLM，日志按 Task 独立
├── sync_config.json           # 配置文件（task 定义、webhook、过滤规则）
├── msgflowtrading.ps1         # PowerShell 主调度器，全天轮询
├── reset_init_time.ps1        # 每日 init_time 重置脚本（01:00 执行）
├── install_msgflowtrading_tasks.ps1  # 安装/重建 Task Scheduler 任务计划
├── tmp_state/                 # cursor / 已发消息 ID / URL 去重集合
└── logs/                      # LLM/OCR 调用日志、每日统计
```

---

## 配置文件结构（sync_config.json）

```json
{
  "notify_user_id": "oc_xxx",
  "global_filters": {
    "keywords": [],
    "url_patterns": []
  },
  "tasks": [
    {
      "group_name": "群名",
      "chat_ids": ["oc_xxx"],
      "init_time": "2026-05-30 00:00:00",
      "webhooks": ["https://..."],
      "pre_ocr": "前缀",
      "filter_content": "前缀",
      "skip_time_head": true,
      "url_patterns": [],
      "blacklist": []
    }
  ]
}
```

---

## 常见问题

### Q: cursor 机制是什么？
A: 每处理完一条消息，worker 将 `msg_id|create_time` 写入 `tmp_state/{chat_id}_cursor.txt`。下次启动时从该位置恢复，只拉取新消息。

### Q: init_time 失效了怎么办？
A: 删除对应 chat_id 的 cursor 文件，worker 会从 init_time 重新开始。或手动运行 `reset_init_time.ps1` 重置所有 init_time。

### Q: 为什么消息重复推送？
A: 可能是 cursor 文件未正确写入。检查 `tmp_state/{chat_id}_cursor.txt` 是否存在且格式为 `msg_id|13位时间戳`。

### Q: Auth 过期了怎么办？
A: 运行 `lark-cli auth login` 重新登录。

---

## 依赖

- Python 3.x
- lark-cli（飞书 CLI 工具）
- PowerShell（Windows 计划任务）
- MiniMax API（OCR / VLM）
- beautifulsoup4（仅用于有道云笔记解析）
- python-docx（仅用于 docx 解析）