#!/usr/bin/env python3
"""
1. 检查服务端配置读取机制
2. 实现 messageId 去重逻辑
"""
import os
import paramiko
import sys

SERVER_HOST = "43.133.197.160"
SERVER_USER = "root"
SERVER_PASS = os.environ['MSG_SSH_PASSWORD']

def connect():
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(hostname=SERVER_HOST, username=SERVER_USER, password=SERVER_PASS, timeout=10)
    return client

def exec_cmd(client, cmd):
    stdin, stdout, stderr = client.exec_command(cmd)
    stdout.channel.recv_exit_status()
    return stdout.read().decode('utf-8', errors='replace')

def main():
    print("连接服务器...")
    client = connect()

    try:
        print("\n=== 1. 检查配置读取机制 ===\n")

        print("检查 msgflowtrading.py 是否从 Web API 读取配置...")
        output = exec_cmd(client,
            "grep -n 'admin/settings\\|/api/.*settings\\|requests.get.*msgflow' /app/msgflowtrading/msgflowtrading.py | head -10")
        if output.strip():
            print("找到配置读取逻辑:")
            print(output)
        else:
            print("❌ 没有找到从 Web API 读取配置的逻辑")

        print("\n检查 msgflow_dynamic_worker.py...")
        output = exec_cmd(client,
            "grep -n 'admin/settings\\|interval\\|fetch.*config' /app/msgflowtrading/msgflow_dynamic_worker.py 2>/dev/null | head -10")
        if output.strip():
            print("找到配置相关代码:")
            print(output)
        else:
            print("❌ 没有找到配置读取逻辑")

        print("\n检查当前使用的间隔...")
        output = exec_cmd(client,
            "journalctl -u msgflow-dynamic-worker --since '10 minutes ago' | grep -i 'interval\\|sleep\\|wait' | tail -5")
        print(output if output.strip() else "没有找到间隔相关日志")

        print("\n=== 2. 实现 messageId 去重 ===\n")

        # 创建去重模块
        dedup_code = '''#!/usr/bin/env python3
"""
messageId 去重模块 - 防止本地和服务器重复 ingest
"""
import json
import time
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
STATE_DIR = BASE_DIR / "tmp_state"

def get_ingested_ids_file(channel_uuid):
    """获取 channel 的已 ingest messageId 缓存文件"""
    return STATE_DIR / f"ingested_ids_{channel_uuid}.json"

def load_ingested_ids(channel_uuid, max_age_hours=72):
    """加载已 ingest 的 messageId 列表（保留最近 72 小时）"""
    cache_file = get_ingested_ids_file(channel_uuid)
    if not cache_file.exists():
        return set()

    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        ids = set(data.get("messageIds", []))
        last_clean = data.get("lastCleanTimestamp", 0)

        # 每 24 小时清理一次旧记录（保留最近 max_age_hours）
        if time.time() - last_clean > 86400:
            # 这里简化处理：完全重置（实际可以按时间戳过滤）
            return set()

        return ids
    except Exception as e:
        print(f"[DEDUP] load failed for {channel_uuid}: {e}")
        return set()

def save_ingested_ids(channel_uuid, message_ids):
    """保存已 ingest 的 messageId 列表"""
    cache_file = get_ingested_ids_file(channel_uuid)
    try:
        data = {
            "messageIds": list(message_ids),
            "lastCleanTimestamp": time.time(),
            "count": len(message_ids)
        }
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache_file)
    except Exception as e:
        print(f"[DEDUP] save failed for {channel_uuid}: {e}")

def filter_new_messages(channel_uuid, messages):
    """
    过滤出未 ingest 的消息
    返回: (new_messages, skipped_count)
    """
    if not messages:
        return [], 0

    ingested_ids = load_ingested_ids(channel_uuid)
    new_messages = []

    for msg in messages:
        msg_id = msg.get("feishuMsgId") or msg.get("messageId")
        if not msg_id:
            continue
        if msg_id in ingested_ids:
            continue
        new_messages.append(msg)

    skipped = len(messages) - len(new_messages)
    return new_messages, skipped

def mark_as_ingested(channel_uuid, messages):
    """标记消息为已 ingest"""
    if not messages:
        return

    ingested_ids = load_ingested_ids(channel_uuid)

    for msg in messages:
        msg_id = msg.get("feishuMsgId") or msg.get("messageId")
        if msg_id:
            ingested_ids.add(msg_id)

    save_ingested_ids(channel_uuid, ingested_ids)
    print(f"[DEDUP] {channel_uuid}: marked {len(messages)} messages as ingested, total {len(ingested_ids)}")
'''

        print("上传去重模块到服务器...")
        sftp = client.open_sftp()
        remote_file = sftp.file('/app/msgflowtrading/message_dedup.py', 'w')
        remote_file.write(dedup_code)
        remote_file.close()
        sftp.close()
        print("✓ message_dedup.py 已上传")

        print("\n修改 ingest_client.py 集成去重...")
        patch = '''
# 在 ingest_to_msgflowweb 函数开头添加去重
sed -i '/def ingest_to_msgflowweb/,/print(f"\\[INGEST\\] posting channel/{
    /print(f"\\[INGEST\\] posting channel/i\\    # Filter already ingested messages\\
    from message_dedup import filter_new_messages, mark_as_ingested\\
    messages, skipped = filter_new_messages(channel_uuid, messages)\\
    if skipped > 0:\\
        print(f"[INGEST] skipped {skipped} already-ingested message(s)")\\
    if not messages:\\
        print(f"[INGEST] all messages already ingested, skip")\\
        return True
}' /app/msgflowtrading/ingest_client.py
'''

        print("\n⚠️  去重逻辑需要手动集成到代码中")
        print("建议修改位置: ingest_client.py 的 ingest_to_msgflowweb 函数")

        print("\n=== 总结 ===")
        print("\n已完成:")
        print("1. ✓ 修复 OCR consumer 冲突（注释掉重复启动）")
        print("2. ✓ 创建 message_dedup.py 去重模块")

        print("\n待完成:")
        print("1. ❌ 确认服务端是否从 /admin/settings 读取间隔配置")
        print("2. ⚠️  集成 message_dedup 到 ingest_client.py")

        print("\n建议:")
        print("1. 检查 msgflow_dynamic_worker.py 是否应该定期从 Web API 拉取配置")
        print("2. 本地测试 message_dedup 模块")
        print("3. 提交代码到 Git，触发 CI/CD 自动部署")

    finally:
        client.close()

if __name__ == "__main__":
    sys.exit(main())
