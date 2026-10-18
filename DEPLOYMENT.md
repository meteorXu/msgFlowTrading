# msgFlowTrading 部署文档

## 系统重装后的恢复步骤

### 1. Python 依赖安装

```bash
pip install requests anthropic Pillow
```

**关键依赖：**
- `requests` - HTTP 客户端，用于调用 msgFlowWeb API
- `anthropic` - Claude API 客户端，用于 OCR 文本处理
- `Pillow (PIL)` - 图像处理库，用于 OCR 图片预处理

### 2. lark-cli 安装与授权

#### 安装 lark-cli
```bash
npm install -g @larksuite/cli
```

#### 配置身份默认为用户（User）
```bash
lark-cli config default-as user
```

**重要：** 必须使用 **user 身份**读取消息，因为 Bot 未加入群聊。

#### 授权正确的权限 scope

执行以下命令获取授权链接：
```bash
lark-cli auth login --scope "im:message.group_msg:get_as_user im:message.p2p_msg:get_as_user im:message.reactions:read im:message:readonly" --no-wait --json
```

生成二维码：
```bash
lark-cli auth qrcode "<verification_url>" --output auth_qr.png
```

用飞书 APP 扫码完成授权后，执行：
```bash
lark-cli auth login --device-code "<device_code>"
```

**关键权限说明：**
- `im:message.group_msg:get_as_user` - **必需**，用户身份读取群消息
- `im:message.p2p_msg:get_as_user` - **必需**，用户身份读取私聊消息
- `im:message.reactions:read` - 读取消息表情
- `im:message:readonly` - 消息只读权限

#### 验证授权状态
```bash
# 检查健康状态
lark-cli doctor

# 查看已授权的权限
lark-cli auth scopes | grep "message"

# 测试读取消息（替换为实际 chat_id）
lark-cli im +chat-messages-list --chat-id oc_xxxxx --limit 5
```

### 3. 创建必要目录

```bash
mkdir -p tmp_state
mkdir -p logs
```

### 4. 常见问题排查

#### 错误 99992351
**原因：** 缺少用户身份读取消息的权限 scope  
**解决：** 重新执行上述授权步骤，确保包含 `im:message.group_msg:get_as_user` 等权限

#### 错误 230002: "Bot/User can NOT be out of the chat"
**原因：** 使用 Bot 身份调用 API，但 Bot 未加入群聊  
**解决：** 确保 `lark-cli config default-as` 设置为 `user`

#### [LEASE] acquire failed: [WinError 2] 系统找不到指定的文件
**原因：** `tmp_state` 目录不存在  
**解决：** 创建 `tmp_state` 目录

#### 程序运行但 fetched=0 pushed=0
**可能原因：**
1. 权限 scope 不足（见上述授权步骤）
2. 飞书 API 临时故障（查看日志具体错误码）
3. init_time 设置问题（检查 sync_config.json）

### 5. 远端文件同步（可选）

如果远端服务器有 cursor 文件，可以同步到本地避免重新初始化：

```bash
# 方式 1: 通过 git（如果 cursor 文件已提交）
git pull origin master

# 方式 2: 手动复制
# 从远端复制 tmp_state/*.cur 到本地 tmp_state/ 目录
```

### 6. 验证运行

```bash
# 单次执行测试
python msgflowtrading.py

# 检查日志
tail -f logs/task_1_$(date +%Y-%m-%d).log
```

**成功标志：**
- 批次摘要显示 `fetched > 0` 或 `pushed > 0`
- 日志中出现 `__FETCHED__` 和 `__PUSH_OK__` 标记

## 经验教训总结

### 关键发现

1. **lark-cli 必须使用 user 身份**
   - Bot 身份需要 Bot 加入所有群聊（不现实）
   - User 身份可以读取用户自己已加入的群聊消息

2. **权限 scope 必须明确指定**
   - 之前使用 `--domain im` 授权了很多权限，但缺少关键的 `im:message.group_msg:get_as_user`
   - 必须显式请求用户身份读取消息的权限

3. **飞书 API 的两种调用方式**
   - 旧 API: `/open-apis/im/v1/messages` (代码当前使用)
   - 新命令: `lark-cli im +chat-messages-list` (推荐)
   - 代码中使用 PowerShell 包装调用，某些情况下可能失败

4. **环境差异**
   - 系统重装后，Python 依赖需要重新安装
   - lark-cli 需要重新授权（token 不会自动迁移）
   - 必须创建 `tmp_state` 等工作目录

### 改进建议

1. 考虑迁移到 lark-cli 的高级命令（`+chat-messages-list`）而非底层 API
2. 添加依赖检查脚本（自动检测缺失的 Python 包和 lark-cli）
3. 添加授权检查脚本（验证必需的 scope 是否已授权）
4. 将 cursor 文件备份到远端（避免重装后丢失进度）

---

**最后更新：** 2026-10-15  
**适用版本：** lark-cli 1.0.98+
