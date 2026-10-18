# GitHub Webhook CI/CD 配置指南

## 配置步骤

### 1. 进入仓库设置
- 打开 GitHub 仓库
- 点击 **Settings** 标签
- 左侧菜单选择 **Webhooks**

### 2. 添加 Webhook
- 点击 **Add webhook** 按钮

### 3. 填写 Webhook 信息

| 字段 | 值 |
|------|-----|
| **Payload URL** | `http://43.133.197.160:5000/webhook/github` |
| **Content type** | `application/json` |
| **Secret** | `msgflow-2024-secret` |

### 4. 选择触发事件
- 勾选 **Let me select individual events**
- 仅勾选 **Pushes**
- 点击 **Add webhook**

### 5. 验证配置
配置完成后，可以在 webhook 页面看到最近的请求记录。

---

## 工作流程

1. **本地开发**
   ```bash
   git add .
   git commit -m "your message"
   git push origin master
   ```

2. **GitHub 触发 webhook**
   - GitHub 自动发送 webhook 请求到服务器

3. **服务器自动部署**
   - 接收 webhook → 拉取最新代码 → 重启 msgflowtrading 服务
   - 整个过程在后台进行

4. **查看部署日志**
   ```bash
   # 在服务器上查看
   ssh root@43.133.197.160
   journalctl -u msgflow-webhook.service -f
   
   # 或查看 webhook 日志
   tail -f /var/log/msgflow_webhook.log
   ```

---

## 手动测试部署

在配置完成后可以测试：

```bash
# 手动触发一次部署（无需 push）
curl -X POST http://43.133.197.160:5000/deploy/manual
```

---

## 故障排查

### Webhook 请求失败
- 检查服务器防火墙是否开放 5000 端口
- 确认 webhook 服务在运行：`systemctl status msgflow-webhook.service`
- 查看 GitHub webhook 的 **Recent Deliveries** tab 查看失败原因

### 部署不生效
- 检查 Secret 是否正确：`msgflow-2024-secret`
- 确保只监听 master 分支的 push 事件
- 查看服务器日志：`journalctl -u msgflow-webhook.service -f`

### 权限错误
- 确保代码仓库在 `/opt/msgflow/msgflowtrading` 目录
- 确保 root 用户有读写权限

---

## 监控和维护

### 定期检查
```bash
# 查看 webhook 服务状态
systemctl status msgflow-webhook.service

# 查看最近 100 行日志
journalctl -u msgflow-webhook.service -n 100
```

### 重启 webhook 服务
```bash
systemctl restart msgflow-webhook.service
```

### 更新 webhook secret（如需要）
编辑 `/opt/msgflow/msgflowtrading/webhook_server.py` 第 14 行，更改 `WEBHOOK_SECRET` 值，然后重启服务。

---

**配置完成后，每次 push 到 master 分支都会自动部署！**
