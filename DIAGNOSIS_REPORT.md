# 服务端 Trading 问题完整诊断报告

## 🔴 核心问题

**服务端 msgflow-dynamic-worker 启动后卡死，无法拉取消息**

## 📊 问题分析

### 1. 已解决的问题
✅ **CREATE_NO_WINDOW 跨平台问题**
- 问题：`lark_client.py` 直接使用 `subprocess.CREATE_NO_WINDOW`（Windows 专属）
- 修复：已修复为 `subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0`
- 状态：代码已推送，webhook 已部署

### 2. 当前问题（主要）
🔴 **进程启动后卡死在网络请求**
- 现象：服务重启后完全无日志输出
- 原因：进程卡在 syscall 7 (poll)，正在等待网络 I/O
- 位置：很可能是 `msgflow_dynamic_worker.py` 的 `get_fetch_interval()` 或 `sync_channels()`

### 3. 为什么没有拉取到消息
```
fetched=0 pushed=0 ingested=0
```
原因链：
1. `lark_client.py` 有 CREATE_NO_WINDOW 错误 → 任务崩溃
2. 修复后推送 → Webhook 触发部署 → 服务重启
3. 新进程启动时卡在获取配置 → 完全无法运行
4. 无法运行 → 无法拉取消息 → fetched=0

## 🔧 可能的原因

### 原因 A：API 请求超时或挂起
```python
# msgflow_dynamic_worker.py Line 24
response = requests.get(SETTINGS_API, timeout=10)  # 可能卡在这里
```

可能性：
- `https://msgflow.vip/api/admin/settings` 响应慢或挂起
- DNS 解析问题
- SSL 证书验证问题
- 网络连接问题

### 原因 B：sync_channels() 卡住
```python
# msgflow_dynamic_worker.py Line 34
response = requests.get(CHANNELS_SYNC_API, timeout=10)
```

## 🎯 解决方案

### 方案 1：添加更详细的日志和错误处理（推荐）

修改 `msgflow_dynamic_worker.py`：

```python
def get_fetch_interval():
    """Fetch the configured interval from admin settings API."""
    print(f"[Worker] Fetching settings from {SETTINGS_API}...")
    try:
        response = requests.get(SETTINGS_API, timeout=10)
        print(f"[Worker] Settings response: {response.status_code}")
        if response.status_code == 200:
            settings = response.json()
            interval = settings.get("fetch_interval_seconds")
            if interval:
                print(f"[Worker] Got interval: {interval}s")
                return int(interval)
    except Exception as e:
        print(f"[Worker] Failed to fetch settings: {e}")
        print(f"[Worker] Using default interval: {DEFAULT_INTERVAL}s")
    return DEFAULT_INTERVAL

def main():
    print(f"[Worker] Starting dynamic interval worker")
    print(f"[Worker] Settings API: {SETTINGS_API}")
    print(f"[Worker] Channels sync API: {CHANNELS_SYNC_API}")
    print(f"[Worker] Python version: {sys.version}")
    print(f"[Worker] Working directory: {os.getcwd()}")
    
    # 立即打印，确保日志输出
    sys.stdout.flush()
    
    # ... 继续原有逻辑
```

### 方案 2：降级到不依赖 API 的模式

如果 API 持续有问题，可以：
1. 直接使用固定的 30 秒间隔
2. 从环境变量读取配置
3. 跳过 sync_channels，只用本地 sync_config.json

### 方案 3：诊断性修复

创建一个测试脚本验证 API 可访问性：

```python
#!/usr/bin/env python3
import requests
import sys

API_BASE = "https://msgflow.vip"
SETTINGS_API = f"{API_BASE}/api/admin/settings"

print(f"Testing {SETTINGS_API}...")
try:
    response = requests.get(SETTINGS_API, timeout=10)
    print(f"Status: {response.status_code}")
    print(f"Response: {response.text[:200]}")
except Exception as e:
    print(f"Error: {e}")
    sys.exit(1)
```

## 📝 立即行动

### 选项 A：修复代码并重新部署
1. 修改 `msgflow_dynamic_worker.py` 添加详细日志
2. 添加 `sys.stdout.flush()` 确保日志输出
3. Git commit + push
4. 等待自动部署

### 选项 B：手动诊断
需要用户授权：
```
停止 msgflow-dynamic-worker 服务，手动运行并查看输出
```

手动运行命令：
```bash
ssh root@43.133.197.160
systemctl stop msgflow-dynamic-worker
cd /root/msgflowtrading
python3 -u msgflow_dynamic_worker.py
# 观察输出，看卡在哪里
```

### 选项 C：临时绕过 API
修改 service 环境变量：
```bash
# 添加固定间隔，不依赖 API
Environment="FETCH_INTERVAL=30"
```

然后修改代码读取环境变量：
```python
def get_fetch_interval():
    # 优先从环境变量读取
    env_interval = os.environ.get("FETCH_INTERVAL")
    if env_interval:
        return int(env_interval)
    # 然后尝试 API
    try:
        response = requests.get(SETTINGS_API, timeout=10)
        ...
```

## 🎯 建议的下一步

**我建议：**

1. **立即修复**：修改 `msgflow_dynamic_worker.py` 添加启动日志
2. **推送部署**：让自动部署系统更新代码
3. **观察日志**：看是否能看到启动过程的详细输出
4. **如果还是卡住**：需要手动运行诊断（需要用户授权停止服务）

要我现在开始实施方案 1（添加详细日志）吗？
