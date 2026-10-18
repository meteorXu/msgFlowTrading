# 部署启动流程对比分析

## 问题1：Git Push 自动部署不工作

### 本地 Windows GUI 启动流程

**启动方式：** `scheduler_gui.ps1` → Windows Task Scheduler

**完整流程：**

1. **GUI 创建任务** (`scheduler_gui.ps1` L768-803)
   ```powershell
   # 创建多个 mf_01, mf_02... 任务
   $arg = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$SCRIPT`" -Interval $interval"
   Register-ScheduledTask -TaskName $taskName -Trigger $trigger -Action $action
   ```

2. **Task Scheduler 定时触发** `msgflowtrading.ps1`
   - 执行：`powershell.exe -ExecutionPolicy Bypass -WindowStyle Hidden -File "msgflowtrading.ps1" -Interval 60`

3. **msgflowtrading.ps1 启动 Python**
   ```powershell
   $pythonExe = "E:\Python\Python313\python.exe"
   $psi.Arguments = "`"$BASE_DIR\msgflowtrading.py`" $Interval"
   ```

4. **OCR Consumer 启动** (`scheduler_gui.ps1` L347-396)
   ```powershell
   # 启动 N 个 OCR consumer 进程
   for ($index = 0; $index -lt $count; $index++) {
       $psi.FileName = $PYTHON_EXE
       $psi.Arguments = "`"$BASE_DIR\ocr_queue_consumer.py`""
       $psi.EnvironmentVariables["OCR_QUEUE_CONSUMER_COUNT"] = [string]$count
       $psi.EnvironmentVariables["OCR_QUEUE_CONSUMER_INDEX"] = [string]$index
       [System.Diagnostics.Process]::Start($psi)
   }
   ```

### 服务端 Linux 自动部署流程

**预期方式：** GitHub Webhook → `webhook_server.py` → `systemctl restart msgflowtrading`

**当前配置：**

1. **Webhook 接收** (`webhook_server.py` L60-94)
   ```python
   def deploy():
       # 1. 拉取代码
       run_command(f"git pull origin {GIT_BRANCH}", cwd=SERVER_PATH)
       
       # 2. 重启服务
       run_command("systemctl restart msgflowtrading", cwd=None)  # ❌ 问题在这里
   ```

2. **问题所在：**
   - ❌ 代码中尝试执行 `systemctl restart msgflowtrading`
   - ❌ 但是 **没有找到 `msgflowtrading.service` 文件**
   - ❌ 服务端实际使用的是 **cron 方式**，不是 systemd service

### 服务端实际运行方式（根据 deploy/debian-cron）

服务端应该是通过 **cron** 运行，而不是 systemd service：

```bash
# /etc/cron.d/msgflow-cron 中应该有类似：
*/1 * * * * root cd /opt/msgflow/msgflowtrading && python3 msgflowtrading.py 60
```

或者通过定时任务调用 `run.sh`。

### 🔴 核心问题

1. **webhook_server.py 的 deploy() 函数错误地尝试重启一个不存在的 systemd service**
2. **服务端可能使用 cron，但 webhook 没有对应的重启逻辑**
3. **即使 git pull 成功，代码也不会重新加载（cron 按原有计划继续运行旧代码）**

---

## 问题2：Channel 同步逻辑问题

### 当前同步流程

#### Windows 本地（reset_init_time.ps1）

```powershell
# L11: 调用 Python 刷新 channels
& $pythonExe $tradingScript --refresh-channels
```

#### Python 实现（msgflowtrading.py）

```python
def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--refresh-channels":
        with open(CONFIG_FILE, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        _refresh_tasks_from_msgflowweb(cfg)  # ← 这个函数从 Web 拉取 channels
        return
```

### 同步方向分析

**预期流程：**
1. 用户在 `https://msgflow.vip/admin/channels` 增删改 channel
2. 自动同步到 GitHub `sync_config.json`
3. 服务端 git pull 获取最新配置

**当前实际流程：**
1. 用户在 `https://msgflow.vip/admin/channels` 修改
2. ❌ **没有自动推送到 GitHub**
3. 本地/服务端通过 `--refresh-channels` 从 Web API 拉取：
   ```python
   # sync_channels_from_web.py L15
   WEB_SYNC_URL = "https://www.msgflow.vip/api/admin/channels/sync"
   ```

### 🔴 Channel 同步问题

**问题：** 用户提到"应该是 https://msgflow.vip/admin/channels 增减修改后自动同步到 GitHub 的 sync_config.json"

**当前状态：**
- ✅ 存在从 Web 到本地的单向同步（`sync_channels_from_web.py`）
- ❌ **不存在从 Web 到 GitHub 的自动推送**
- ❌ 修改 Web 后，需要手动或定时任务调用 `--refresh-channels` 才会更新本地配置

**需要实现：**
1. Web 端修改 channel 后触发 webhook 或定时任务
2. 自动更新 GitHub 仓库的 `sync_config.json`
3. 或者改为完全从 Web API 实时读取，不依赖 git 同步

---

## 解决方案

### 方案1：修复 Webhook 部署（推荐）

#### 1.1 确定服务端实际使用的启动方式

需要在服务端检查：

```bash
# 检查是否有 systemd service
systemctl status msgflowtrading
ls -la /etc/systemd/system/msgflow*.service

# 检查 cron 配置
crontab -l
ls -la /etc/cron.d/msgflow*
cat /etc/cron.d/msgflow-cron  # 如果存在
```

#### 1.2 创建合适的 systemd service（如果使用 systemd）

创建 `/etc/systemd/system/msgflowtrading.service`:

```ini
[Unit]
Description=MsgFlow Trading Message Collector
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/msgflow/msgflowtrading
Environment="PYTHONIOENCODING=utf-8"
ExecStart=/usr/bin/python3 /opt/msgflow/msgflowtrading/msgflowtrading.py 60
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

同时需要 OCR consumer service:

```ini
[Unit]
Description=MsgFlow OCR Queue Consumer
After=network.target msgflowtrading.service

[Service]
Type=simple
User=root
WorkingDirectory=/opt/msgflow/msgflowtrading
Environment="PYTHONIOENCODING=utf-8"
Environment="OCR_QUEUE_CONSUMER_COUNT=3"
Environment="OCR_QUEUE_CONSUMER_INDEX=0"
ExecStart=/usr/bin/python3 /opt/msgflow/msgflowtrading/ocr_queue_consumer.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

#### 1.3 修改 webhook_server.py 的 deploy 函数

```python
def deploy():
    """部署函数"""
    logger.info("="*60)
    logger.info("开始部署 msgflowtrading...")
    logger.info("="*60)

    try:
        # 1. 拉取最新代码
        logger.info("拉取最新代码...")
        success, out, err = run_command(f"git pull origin {GIT_BRANCH}", cwd=SERVER_PATH)
        if not success:
            logger.error(f"拉取代码失败: {err}")
            return False

        # 2. 检查服务类型并重启
        logger.info("检查服务运行方式...")
        
        # 方案A: 如果使用 systemd
        success, out, _ = run_command("systemctl is-active msgflowtrading 2>/dev/null", cwd=None)
        if success and "active" in out:
            logger.info("使用 systemd 方式，重启服务...")
            run_command("systemctl restart msgflowtrading", cwd=None)
            run_command("systemctl restart msgflow-ocr-consumer", cwd=None)
        else:
            # 方案B: 如果使用 cron/手动运行
            logger.info("使用 cron 方式，杀掉旧进程...")
            run_command("pkill -f 'python3.*msgflowtrading.py'", cwd=None)
            run_command("pkill -f 'python3.*ocr_queue_consumer.py'", cwd=None)
            logger.info("进程已停止，将由 cron 在下个周期自动启动")

        logger.info("="*60)
        logger.info("✅ 部署完成")
        logger.info("="*60)
        return True

    except Exception as e:
        logger.error(f"部署异常: {e}")
        return False
```

### 方案2：修复 Channel 同步（双向同步）

#### 2.1 在 Web 端添加 GitHub 推送功能

在 `msgFlowWeb` 中，当 admin 修改 channels 后：

```typescript
// msgFlowWeb/src/app/api/admin/channels/route.ts
// 在修改 channel 后调用

async function syncToGitHub(channels: any[]) {
  // 1. 生成 sync_config.json 内容
  const config = {
    tasks: channels.map(ch => ({
      group_name: ch.name,
      chat_ids: [ch.feishu_chat_id],
      init_time: ch.init_time || "2024-01-01 00:00:00",
      // ... 其他字段
    }))
  };

  // 2. 通过 GitHub API 更新文件
  // 使用 GitHub Personal Access Token
  const response = await fetch(
    'https://api.github.com/repos/meteorXu/msgFlowTrading/contents/sync_config.json',
    {
      method: 'PUT',
      headers: {
        'Authorization': `token ${process.env.GITHUB_TOKEN}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        message: 'Auto-sync channels from Web Admin',
        content: Buffer.from(JSON.stringify(config, null, 2)).toString('base64'),
        sha: currentFileSha, // 需要先 GET 获取当前文件的 sha
      })
    }
  );
}
```

#### 2.2 或者：完全从 Web API 读取（推荐）

不再依赖 `sync_config.json` 文件，而是每次启动时从 Web API 实时获取：

```python
# msgflowtrading.py 启动时
def load_config():
    # 优先从 Web API 获取
    try:
        resp = requests.get("https://www.msgflow.vip/api/admin/channels/sync", timeout=10)
        if resp.ok:
            web_config = resp.json()
            return web_config
    except:
        pass
    
    # 降级到本地文件
    with open(CONFIG_FILE) as f:
        return json.load(f)
```

---

## 推荐实施步骤

### Step 1: 诊断服务端当前状态（立即执行）

登录服务器执行：

```bash
# 检查进程
ps aux | grep msgflowtrading
ps aux | grep ocr_queue_consumer

# 检查 systemd
systemctl list-units | grep msgflow

# 检查 cron
crontab -l
cat /etc/cron.d/msgflow* 2>/dev/null

# 检查 webhook 服务
systemctl status msgflow-webhook
journalctl -u msgflow-webhook -n 50
```

### Step 2: 修复部署流程（根据 Step 1 结果）

- 如果使用 cron → 修改 webhook_server.py 使用 pkill 方式
- 如果没有定时任务 → 创建 systemd service + 修改 webhook 重启命令

### Step 3: 修复 Channel 同步

选择方案：
- **方案A**：在 Web 端添加推送到 GitHub 的逻辑
- **方案B**：改为完全从 Web API 实时读取（更简单，推荐）

---

## 对比总结

| 项目 | Windows 本地 | Linux 服务端（预期） | Linux 服务端（实际问题） |
|------|-------------|-------------------|---------------------|
| **启动方式** | Task Scheduler | systemd service | ❓ 未知（可能是 cron） |
| **消息拉取** | msgflowtrading.py | msgflowtrading.py | ✅ 相同 |
| **OCR Consumer** | GUI 启动多进程 | 应该由 service 管理 | ❓ 未知 |
| **配置来源** | sync_config.json | sync_config.json | ✅ 相同 |
| **Channel 更新** | 手动点 GUI "Run" | 自动 git pull | ❌ git pull 后未重启 |
| **重启机制** | GUI Stop/Start | systemctl restart | ❌ service 不存在 |

**关键差异：**
1. 本地通过 GUI 手动控制启停，服务端期望自动化但实际未实现
2. Webhook 假设存在 systemd service，但可能实际使用 cron
3. Channel 更新需要双向同步，但当前只有单向 API 拉取
