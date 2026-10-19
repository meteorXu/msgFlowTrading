#!/usr/bin/env python3
"""
Clean invalid "请升级至最新版本客户端" messages and re-ingest affected channels.

This script:
1. Finds all messages with "请升级至最新版本客户端，以查看内容" content
2. Identifies affected channels
3. Deletes these invalid messages from database
4. Triggers re-ingest for affected channels to get correct content
"""

import os
import sys
import json
import subprocess
from pathlib import Path
from collections import defaultdict
from datetime import datetime

# Add current directory to path
sys.path.insert(0, str(Path(__file__).parent))

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "sync_config.json"


def query_invalid_messages():
    """Query all invalid messages using docker exec psql."""

    cmd = '''docker exec msgflow-postgres psql -U msgflow -d msgflow -t -c "
SELECT
  m.id,
  m.\\"channelId\\",
  m.\\"feishuMsgId\\",
  m.\\"createdAt\\",
  m.content
FROM \\"Message\\" m
WHERE m.content = '请升级至最新版本客户端，以查看内容'
ORDER BY m.\\"createdAt\\" ASC
" -A -F '|' '''

    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)

    if result.returncode != 0:
        raise Exception(f"Query failed: {result.stderr}")

    rows = []
    for line in result.stdout.strip().split('\n'):
        if not line or line.startswith('-'):
            continue
        parts = line.split('|')
        if len(parts) >= 5:
            rows.append({
                'id': parts[0].strip(),
                'channelId': parts[1].strip(),
                'feishuMsgId': parts[2].strip(),
                'createdAt': parts[3].strip(),
                'content': parts[4].strip()
            })

    return rows


def get_channel_info(channel_id):
    """Get channel name and chat_id from sync_config.json."""

    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = json.load(f)

        for channel in config.get('channels', []):
            if channel.get('id') == channel_id:
                return {
                    'name': channel.get('name', 'Unknown'),
                    'chat_id': channel.get('chat_id', ''),
                    'init_time': channel.get('init_time', '2026-01-01 00:00:00')
                }
    except Exception as e:
        print(f"  ⚠️ Error reading config: {e}")

    return {'name': 'Unknown', 'chat_id': '', 'init_time': '2026-01-01 00:00:00'}


def delete_invalid_messages(message_ids):
    """Delete invalid messages from database."""

    if not message_ids:
        return 0

    # Build SQL for deletion
    ids_str = "', '".join(message_ids)

    cmd = f'''docker exec msgflow-postgres psql -U msgflow -d msgflow -c "
DELETE FROM \\"Message\\" WHERE id IN ('{ids_str}');
" '''

    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)

    if result.returncode != 0:
        raise Exception(f"Delete failed: {result.stderr}")

    # Extract deleted count from output
    for line in result.stdout.split('\n'):
        if 'DELETE' in line:
            parts = line.split()
            if len(parts) >= 2:
                return int(parts[1])

    return 0


def trigger_reingest(channel_id, chat_id, init_time):
    """Trigger re-ingest for a channel by running msgflow_worker.py."""

    if not chat_id:
        return False

    cmd = f'cd /root/msgflowtrading && python3 msgflow_worker.py "{channel_id}" "{chat_id}" "{init_time}" 2>&1'

    result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=300)

    return result.returncode == 0


def main():
    """Main execution function."""

    print("="*80)
    print("🧹 Cleaning Invalid Messages and Re-ingesting Channels")
    print("="*80)

    # Step 1: Query invalid messages
    print("\n1️⃣ Querying invalid messages...")

    try:
        messages = query_invalid_messages()
    except Exception as e:
        print(f"❌ Query failed: {e}")
        return 1

    total_messages = len(messages)
    print(f"✅ Found {total_messages} invalid messages")

    if total_messages == 0:
        print("\n✅ No invalid messages to clean")
        return 0

    # Step 2: Group by channel
    print("\n2️⃣ Grouping by channel...")
    by_channel = defaultdict(list)

    for msg in messages:
        by_channel[msg['channelId']].append(msg)

    affected_channels = len(by_channel)
    print(f"✅ Affected channels: {affected_channels}")

    # Print channel summary
    print("\n📊 Channel breakdown:")
    for channel_id, msgs in sorted(by_channel.items(), key=lambda x: len(x[1]), reverse=True):
        channel_info = get_channel_info(channel_id)
        print(f"  • {channel_info['name'][:30]:30} : {len(msgs):4} messages")

    # Step 3: Confirm deletion
    print("\n" + "="*80)
    print("⚠️  WARNING: This will delete all invalid messages from database!")
    print("="*80)
    print(f"Total messages to delete: {total_messages}")
    print(f"Affected channels: {affected_channels}")

    # Auto-confirm if running non-interactively
    if not sys.stdin.isatty():
        print("\n✅ Auto-confirming in non-interactive mode...")
        confirm = 'yes'
    else:
        confirm = input("\nType 'yes' to proceed: ").strip().lower()

    if confirm != 'yes':
        print("❌ Operation cancelled")
        return 0

    # Step 4: Delete invalid messages
    print("\n3️⃣ Deleting invalid messages from database...")

    all_message_ids = [msg['id'] for msg in messages]

    # Delete in batches of 100 to avoid command line limits
    batch_size = 100
    total_deleted = 0

    for i in range(0, len(all_message_ids), batch_size):
        batch = all_message_ids[i:i+batch_size]
        try:
            deleted = delete_invalid_messages(batch)
            total_deleted += deleted
            print(f"  ✅ Deleted batch {i//batch_size + 1}: {deleted} messages")
        except Exception as e:
            print(f"  ❌ Batch {i//batch_size + 1} failed: {e}")

    print(f"\n✅ Total deleted: {total_deleted} messages")

    # Step 5: Re-ingest affected channels
    print("\n4️⃣ Re-ingesting affected channels...")
    print("⚠️  This may take several minutes per channel...")

    success_count = 0
    error_count = 0

    for channel_id, msgs in by_channel.items():
        channel_info = get_channel_info(channel_id)
        channel_name = channel_info['name'][:30]
        chat_id = channel_info['chat_id']
        init_time = channel_info['init_time']

        if not chat_id:
            print(f"  ⚠️  {channel_name:30} : No chat_id, skipping")
            error_count += 1
            continue

        print(f"  🔄 {channel_name:30} : Re-ingesting...", end='', flush=True)

        try:
            if trigger_reingest(channel_id, chat_id, init_time):
                print(f" ✅ Done")
                success_count += 1
            else:
                print(f" ❌ Failed")
                error_count += 1
        except Exception as e:
            print(f" ❌ Error: {e}")
            error_count += 1

    # Summary
    print("\n" + "="*80)
    print("📊 Final Summary")
    print("="*80)
    print(f"Invalid messages deleted:  {total_deleted}")
    print(f"Channels re-ingested:      {success_count}")
    print(f"Channels failed/skipped:   {error_count}")
    print("="*80)

    if success_count > 0:
        print("\n✅ Cleanup complete! Check database to verify correct content.")
        print("   Monitor with: journalctl -u msgflow-dynamic-worker -f")

    return 0 if error_count == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n⚠️ Operation interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"\n\n❌ Operation failed: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
