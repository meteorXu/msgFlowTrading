# 平台差异说明文档

## 核心差异

### 1. 操作系统
- **本地**: Windows 10 (win32)
- **服务器**: Debian Linux (linux)

### 2. 任务调度
- **Windows**: Task Scheduler + PowerShell 脚本
  - GUI: `scheduler_gui.ps1`
  - Worker: `msgflowtrading.ps1` → `msgflowtrading.py`
  
- **Linux**: systemd + cron
  - Service: `msgflow-dynamic-worker.service`
  - Worker: 直接运行 `msgflowtrading.py`
  - Cron: `/etc/cron.d/` 定时任务

### 3. 路径差异
- **Windows**: 
  - 反斜杠: `E:\msgflow\msgflowtrading`
  - Python: `E:\Python\Python313\python.exe`
  
- **Linux**:
  - 正斜杠: `/root/msgflowtrading` 或 `/opt/msgflow/msgflowtrading`
  - Python: `/usr/bin/python3`

### 4. 进程检查
- **Windows**: 
  ```powershell
  Get-Process | Where-Object {$_.CommandLine -like "*msgflowtrading*"}
  ```
  
- **Linux**:
  ```bash
  ps aux | grep msgflowtrading
  pgrep -f msgflowtrading
  ```

### 5. lark-cli 调用
- **Windows**: 需要通过 PowerShell 调用
  ```powershell
  powershell -Command "lark-cli im messages send..."
  ```
  
- **Linux**: 直接调用
  ```bash
  lark-cli im messages send...
  ```

### 6. 配置文件编码
- **Windows**: UTF-8 with BOM 可能存在
- **Linux**: UTF-8 without BOM (标准)

## msgflowtrading.py 中的跨平台处理

已实现的跨平台兼容：
```python
IS_WINDOWS = sys.platform == "win32"

# Line 72-85: lark-cli 调用
if IS_WINDOWS:
    subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-Command", ...])
else:
    subprocess.run(["lark-cli", "im", "messages", "send-text", ...])
```

## 部署差异

### Windows 本地部署
1. 运行 `scheduler_gui.ps1`
2. GUI 界面配置任务
3. 创建 Task Scheduler 任务 (mf_01, mf_02, ...)
4. 启动 OCR consumers

### Linux 服务器部署
1. Webhook 自动触发 `git pull`
2. Systemd 服务自动重启
3. OCR consumers 由 systemd 管理
4. 日志通过 `journalctl` 查看

## 需要注意的兼容性问题

### 1. CREATE_NO_WINDOW (已修复)
- Windows: `subprocess.CREATE_NO_WINDOW`
- Linux: 不存在此常量，需要条件判断

### 2. 文件路径
所有路径使用 `pathlib.Path` 自动处理平台差异

### 3. 环境变量 PATH
- Windows: `npm_bin` 和 `jq_bin` 在特定路径
- Linux: 通常在 `/usr/bin` 或 `/usr/local/bin`

### 4. 权限
- Windows: 通常以用户权限运行
- Linux: 服务器以 root 运行

## 配置同步策略

### 全局配置 (保留本地)
- `global_filters`
- `notify_user_id`
- `msgflowweb_ingest_url`
- `msgflowweb_ingest_token`
- `ocr_queue_consumer_count`
- `max_parallel_tasks`

### 任务配置 (从 Web 同步)
- `tasks[]` - 完全由 Web API 返回

### Webhooks 配置
- **本地**: 需要 webhooks 推送到飞书群
- **服务器**: webhooks = [] (只 ingest DB，不推送飞书)

## 验证清单

在修改跨平台代码时，确保：
- [ ] 使用 `IS_WINDOWS` 或 `sys.platform` 条件判断
- [ ] 路径使用 `pathlib.Path`
- [ ] subprocess 调用考虑平台差异
- [ ] 不依赖 Windows 特定的常量
- [ ] 测试 Linux 和 Windows 环境
