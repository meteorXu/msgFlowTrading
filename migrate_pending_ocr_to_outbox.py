#!/usr/bin/env python3
"""
Migrate pending OCR images from database to outbox files.
Uses direct database query without custom database_client module.
"""

import os
import sys
import json
from pathlib import Path
from collections import defaultdict

# Add current directory to path
sys.path.insert(0, str(Path(__file__).parent))

from state_store import save_ocr_retry_outbox

# Database connection using environment variables
DATABASE_URL = os.environ.get('DATABASE_URL', 'postgresql://msgflow:msgflow@localhost:5432/msgflow')

def get_db_connection():
    """Get database connection using psycopg2."""
    try:
        import psycopg2
        return psycopg2.connect(DATABASE_URL)
    except ImportError:
        print("❌ psycopg2 not installed, trying subprocess approach...")
        return None

def query_pending_via_subprocess():
    """Query pending images using docker exec psql."""
    import subprocess

    cmd = '''docker exec msgflow-postgres psql -U msgflow -d msgflow -t -c "
SELECT
  mi.id,
  mi.\\"imageKey\\",
  mi.\\"messageId\\",
  mi.\\"createdAt\\",
  m.\\"channelId\\",
  m.\\"feishuMsgId\\"
FROM \\"MessageImage\\" mi
JOIN \\"Message\\" m ON mi.\\"messageId\\" = m.id
WHERE mi.\\"ocrStatus\\" = 'pending'
ORDER BY mi.\\"createdAt\\" ASC
" -A -F '|' '''

    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)

    if result.returncode != 0:
        raise Exception(f"Query failed: {result.stderr}")

    rows = []
    for line in result.stdout.strip().split('\n'):
        if not line or line.startswith('-'):
            continue
        parts = line.split('|')
        if len(parts) >= 6:
            rows.append({
                'id': parts[0].strip(),
                'imageKey': parts[1].strip(),
                'messageId': parts[2].strip(),
                'createdAt': parts[3].strip(),
                'channelId': parts[4].strip(),
                'feishuMsgId': parts[5].strip()
            })

    return rows

def migrate_pending_ocr():
    """Migrate all pending OCR images from database to outbox files."""

    print("="*80)
    print("🔄 Migrating Pending OCR Images to Outbox Files")
    print("="*80)

    # Query pending images
    print("\n1️⃣ Querying pending OCR images...")

    try:
        rows = query_pending_via_subprocess()
    except Exception as e:
        print(f"❌ Query failed: {e}")
        return 1

    total = len(rows)
    print(f"✅ Found {total} pending OCR images")

    if total == 0:
        print("\n✅ No pending images to migrate")
        return 0

    # Group by channel
    print("\n2️⃣ Grouping by channel...")
    by_channel = defaultdict(list)

    for row in rows:
        channel_id = row['channelId']
        # CRITICAL: Use feishuMsgId as messageId for lark-cli
        # lark-cli requires message ID to start with "om_"
        entry = {
            'imageKey': row['imageKey'],
            'messageId': row['feishuMsgId'],  # Use feishuMsgId, not database messageId!
            'createdAt': row['createdAt'],
            'feishuMsgId': row['feishuMsgId'],
            'attempts': 0,
            'id': row['id']
        }
        by_channel[channel_id].append(entry)

    channel_count = len(by_channel)
    print(f"✅ Grouped into {channel_count} channels")

    # Write to outbox files
    print("\n3️⃣ Writing to outbox files...")
    success_count = 0
    error_count = 0

    for channel_uuid, entries in by_channel.items():
        try:
            save_ocr_retry_outbox(channel_uuid, entries)
            success_count += len(entries)
            print(f"  ✅ Channel {channel_uuid[:8]}... : {len(entries)} images")
        except Exception as e:
            error_count += len(entries)
            print(f"  ❌ Channel {channel_uuid[:8]}... : Error - {e}")

    # Summary
    print("\n" + "="*80)
    print("📊 Migration Summary")
    print("="*80)
    print(f"Total images:        {total}")
    print(f"Channels processed:  {channel_count}")
    print(f"Successfully queued: {success_count}")
    print(f"Errors:              {error_count}")
    print("="*80)

    if success_count > 0:
        print("\n✅ Migration complete! OCR consumers should start processing now.")
        print("   Monitor with: journalctl -u msgflow-dynamic-worker -f | grep OCR")
        print("\n   Or restart the service to ensure OCR consumers pick up the queue:")
        print("   systemctl restart msgflow-dynamic-worker")

    return 0 if error_count == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(migrate_pending_ocr())
    except KeyboardInterrupt:
        print("\n\n⚠️ Migration interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"\n\n❌ Migration failed: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
