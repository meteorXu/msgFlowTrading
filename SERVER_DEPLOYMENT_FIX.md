# 服务端 Webhook 部署修复指南

## 🔍 诊断结果

根据自动诊断，发现以下问题：

### 问题1：服务名不匹配
- **Webhook 尝试重启**: `systemctl restart msgflowtrading` ❌
- **实际服务名**: `msgflow-dynamic-worker` ✅
- **结果**: Webhook 执行 git pull 成功，但重启失败，新代码未生效

### 问题2：代码路径不一致  
- **Webhook 更新路径**: `/opt/msgflow/msgflowtrading`
- **实际运行路径**: `/root/msgflowtrading`
- **结果**: 即使 webhook 能重启服务，也会加载旧代码

### 问题3：Channel 同步
- **当前方式**: 每小时第17分钟通过 cron 从 Web API 拉取
- **Cron 任务**: `17 * * * * cd /root/msgflowtrading && /usr/bin/python3 sync_channels_from_web.py`
- **缺失**: Web Admin 修改后不会自动推送到 GitHub

---

## ✅ 修复方案

### 方案A：修复 webhook_server.py（推荐）

登录服务器执行：

```bash
ssh root@43.133.197.160

# 1. 备份现有 webhook
cp /opt/msgflow/msgflowtrading/webhook_server.py /opt/msgflow/msgflowtrading/webhook_server.py.bak

# 2. 编辑 webhook_server.py
nano /opt/msgflow/msgflowtrading/webhook_server.py
```

**修改以下内容：**

**Line 20** 修改为：
```python
SERVER_PATH = "/root/msgflowtrading"  # 改为实际运行的路径
```

**Line 22** 添加：
```python
SERVICE_NAME = "msgflow-dynamic-worker"  # 添加正确的服务名
```

**Line 82** 修改为：
```python
# 修改前：
run_command("systemctl restart msgflowtrading", cwd=None)

# 修改后：
run_command(f"systemctl restart {SERVICE_NAME}", cwd=None)
```

**完整的修复后 deploy() 函数：**

```python
def deploy():
    """部署函数"""
    logger.info("="*60)
    logger.info("开始部署 msgflowtrading...")
    logger.info("="*60)

    try:
        # 1. 拉取最新代码（改为实际路径）
        logger.info(f"拉取最新代码到 {SERVER_PATH}...")
        success, out, err = run_command(f"git pull origin {GIT_BRANCH}", cwd=SERVER_PATH)
        if not success:
            logger.error(f"拉取代码失败: {err}")
            return False

        # 2. 检查代码变化
        logger.info("检查代码差异...")
        success, diff, _ = run_command(f"git diff HEAD~1..HEAD --name-only", cwd=SERVER_PATH)
        if diff:
            logger.info(f"变更文件:\n{diff}")

        # 3. 重启服务（使用正确的服务名）
        logger.info(f"重启 {SERVICE_NAME} 服务...")
        
        # 检查服务状态
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if not success:
            logger.warning(f"{SERVICE_NAME} 服务未运行，尝试启动...")
            run_command(f"systemctl start {SERVICE_NAME}", cwd=None)
        else:
            logger.info(f"{SERVICE_NAME} 服务正在运行，执行重启...")
            run_command(f"systemctl restart {SERVICE_NAME}", cwd=None)

        # 4. 验证服务状态
        import time
        time.sleep(2)
        success, out, _ = run_command(f"systemctl is-active {SERVICE_NAME}", cwd=None)
        if success and "active" in out:
            logger.info(f"✅ {SERVICE_NAME} 服务启动成功")
        else:
            logger.error(f"❌ {SERVICE_NAME} 服务启动失败")
            return False

        logger.info("="*60)
        logger.info("✅ 部署完成")
        logger.info("="*60)
        return True

    except Exception as e:
        logger.error(f"部署异常: {e}")
        return False
```

**3. 重启 webhook 服务：**
```bash
systemctl restart msgflow-webhook
systemctl status msgflow-webhook
```

**4. 测试部署：**
```bash
curl -X POST http://127.0.0.1:5000/deploy/manual
```

**5. 查看日志确认：**
```bash
tail -f /var/log/msgflow_webhook.log
```

---

### 方案B：统一路径到 /opt/msgflow/msgflowtrading

如果希望代码统一在 `/opt/msgflow/msgflowtrading`：

```bash
# 1. 更新 systemd service 文件
nano /etc/systemd/system/msgflow-dynamic-worker.service

# 修改 WorkingDirectory 和 ExecStart：
[Service]
WorkingDirectory=/opt/msgflow/msgflowtrading
ExecStart=/usr/bin/python3 /opt/msgflow/msgflowtrading/msgflow_dynamic_worker.py

# 2. 重新加载并重启
systemctl daemon-reload
systemctl restart msgflow-dynamic-worker

# 3. 修改 cron 任务
crontab -e

# 修改为：
17 * * * * cd /opt/msgflow/msgflowtrading && /usr/bin/python3 sync_channels_from_web.py >> /var/log/msgflow-sync.log 2>&1
```

---

## 🔧 修复 Channel 同步问题

### 当前状态
- ✅ **已有**: cron 每小时从 Web API 拉取 channels
- ❌ **缺失**: Web Admin 修改后不会推送到 GitHub

### 解决方案

#### 选项1：保持现状（推荐，最简单）
当前的 cron + API 拉取方式已经可以工作：
- Web Admin 修改 channel → 保存到数据库
- Cron 每小时拉取 → 更新本地 `sync_config.json`
- 不需要 GitHub 作为中间层

**优点**：
- 简单，已经在工作
- 实时性：最多延迟1小时
- 无需修改 Web 端

**缺点**：
- `sync_config.json` 在 git 中会显示为 untracked

**改进建议**：
```bash
# 将 sync_config.json 加入 .gitignore
echo "sync_config.json" >> /root/msgflowtrading/.gitignore
```

#### 选项2：Web 推送到 GitHub（复杂，需要开发）
需要在 `msgFlowWeb` 中添加功能：

```typescript
// msgFlowWeb/src/app/api/admin/channels/route.ts

async function syncToGitHub(channels: Channel[]) {
  const config = {
    tasks: channels.map(ch => ({
      group_name: ch.name,
      chat_ids: [ch.feishuChatId],
      init_time: ch.initTime,
      // ...
    }))
  };

  // 通过 GitHub API 更新文件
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
        sha: currentSha, // 需要先 GET 获取
      })
    }
  );
}
```

**需要**：
- GitHub Personal Access Token
- 在 Web 端添加这个功能
- 每次修改 channel 时调用

---

## 📊 验证修复

### 1. 测试 Webhook 手动部署
```bash
curl -X POST http://43.133.197.160:5000/deploy/manual
```

应该看到：
```json
{"status":"deploying"}
```

查看日志：
```bash
tail -20 /var/log/msgflow_webhook.log
```

应该看到：
```
开始部署 msgflowtrading...
拉取最新代码到 /root/msgflowtrading...
重启 msgflow-dynamic-worker 服务...
✅ msgflow-dynamic-worker 服务启动成功
✅ 部署完成
```

### 2. 测试 Git Push 自动部署
在本地：
```bash
# 修改任意文件
echo "# test" >> README.md
git add README.md
git commit -m "test: webhook auto deploy"
git push origin master
```

等待几秒，检查服务器：
```bash
ssh root@43.133.197.160

# 查看 webhook 是否收到请求
tail -30 /var/log/msgflow_webhook.log | grep "收到 GitHub webhook"

# 查看服务是否重启
journalctl -u msgflow-dynamic-worker --since "5 minutes ago"
```

### 3. 验证服务正常运行
```bash
# 检查服务状态
systemctl status msgflow-dynamic-worker

# 查看进程
ps aux | grep msgflow_dynamic_worker

# 查看最新日志（带平台标识）
tail -f /root/msgflowtrading/logs/msgflowtrading_*.log
```

应该看到带有 `[Linux@VM-0-6-debian]` 前缀的日志。

---

## 📝 修复脚本（可选）

如果你希望自动化执行上述修复，我已经创建了：
- `fix_server_deployment.py` - 自动修复脚本（需要授权）
- `diagnose_server_deployment.py` - 诊断脚本（只读，已完成）

要授权运行自动修复脚本，你可以：
1. 在 Claude Code 设置中允许远程 Shell 写入
2. 或者手动执行上述步骤

---

## 🎯 对比总结

| 项目 | Windows 本地 | Linux 服务端（修复前） | Linux 服务端（修复后） |
|------|-------------|---------------------|---------------------|
| **启动方式** | Task Scheduler | systemd (dynamic-worker) | systemd (dynamic-worker) ✅ |
| **代码路径** | E:\msgflow\msgflowtrading | /root/msgflowtrading | /root/msgflowtrading ✅ |
| **Webhook 部署** | N/A | ❌ 服务名错误 | ✅ 使用正确服务名 |
| **日志标识** | ❌ 无平台标识 | ❌ 无平台标识 | ✅ [Linux@hostname] |
| **Channel 同步** | GUI 手动 | cron 每小时 | cron 每小时 ✅ |

---

## 🚀 下一步

1. **立即执行**：按照"方案A"修复 webhook_server.py
2. **测试验证**：执行上述验证步骤
3. **监控日志**：观察带平台标识的日志输出
4. **Channel 同步**：如果当前 cron 方式满足需求，保持现状即可

修复完成后，每次 git push 都会自动部署并重启服务！
