# Channels 自动同步到 GitHub 方案

## 需求
Web Admin (https://msgflow.vip/admin/channels) 的任何 add/delete/update 操作后，立即触发同步配置到 GitHub。

## 实现方案

### 方案 A：Web Admin 触发 webhook（推荐）

**架构：**
```
Web Admin 变更 → 调用 webhook → 服务器执行 sync_channels_to_github.py → Push 到 GitHub
```

**优点：**
- 实时同步（变更后立即触发）
- 可靠（Web 端控制触发）
- 简单（不需要轮询）

**实现步骤：**

1. **在服务器上添加 webhook 端点**

修改 `webhook_server.py` 添加新端点：
```python
@app.route('/sync-channels', methods=['POST'])
def sync_channels():
    """接收 Web Admin 的 channels 变更通知"""
    try:
        # 验证 token
        token = request.headers.get('X-Sync-Token')
        if token != os.environ.get('SYNC_TOKEN', 'your-secret-token'):
            return jsonify({'error': 'Unauthorized'}), 401

        # 异步执行同步（不阻塞响应）
        threading.Thread(target=run_sync_script, daemon=True).start()
        
        return jsonify({'status': 'syncing'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def run_sync_script():
    """执行同步脚本"""
    try:
        subprocess.run(
            ['python3', '/root/msgflowtrading/sync_channels_to_github.py'],
            cwd='/root/msgflowtrading',
            timeout=120
        )
    except Exception as e:
        print(f"Sync failed: {e}")
```

2. **Web Admin 端调用**

在 channels 的 add/update/delete 操作成功后：
```javascript
// Web Admin 代码
async function syncToGitHub() {
  try {
    await fetch('http://43.133.197.160:5000/sync-channels', {
      method: 'POST',
      headers: {
        'X-Sync-Token': 'your-secret-token'
      }
    });
  } catch (error) {
    console.error('Sync to GitHub failed:', error);
  }
}

// 在保存 channel 后调用
await saveChannel(data);
await syncToGitHub();
```

### 方案 B：定时轮询（备选）

**架构：**
```
Cron Job (每5分钟) → 检查变更 → 有变更则 Push
```

**实现：**
```bash
# 添加 cron job
*/5 * * * * cd /root/msgflowtrading && python3 sync_channels_to_github.py >> /var/log/channels_sync.log 2>&1
```

**缺点：**
- 最多 5 分钟延迟
- 即使没变更也会执行
- 不是实时的

## 当前 sync_channels_to_github.py 已实现

✅ 从 Web API 获取配置  
✅ 更新 sync_config.json  
✅ Git pull（先拉取远程）  
✅ Git commit  
✅ Git push  

## 需要决定的问题

1. **采用哪个方案？**
   - 推荐方案 A（实时 webhook）
   - 或者方案 B（定时轮询）

2. **Web Admin 是否可以修改？**
   - 如果可以，我们修改 Web Admin 在变更后调用 webhook
   - 如果不可以，使用定时轮询方案

3. **移除其他同步方法**
   - 需要移除 `msgflow_dynamic_worker.py` 中的 `sync_channels()` 吗？
   - 还是保留作为备份？

## 下一步行动

请告诉我：
1. Web Admin 代码是否可以修改？
2. 你倾向于使用哪个方案？
3. 我现在应该：
   - 修改 webhook_server.py 添加端点？
   - 还是配置 cron job？
   - 还是两者都做（webhook + cron 作为备份）？
