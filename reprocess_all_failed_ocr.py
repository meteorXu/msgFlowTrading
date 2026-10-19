#!/usr/bin/env python3
"""
Re-process all failed and pending OCR images.
This script moves all pending/failed OCR entries back to retry outbox for reprocessing.
"""

import json
import os
import sys
import subprocess
from pathlib import Path
from collections import defaultdict

# Add current directory to path
sys.path.insert(0, str(Path(__file__).parent))

from state_store import STATE_DIR, save_ocr_retry_outbox

def query_failed_pending_via_subprocess():
    """Query pending and failed images using docker exec psql."""
    cmd = '''docker exec msgflow-postgres psql -U msgflow -d msgflow -t -c "
SELECT
  mi.id,
  mi.\\"imageKey\\",
  mi.\\"messageId\\",
  mi.\\"createdAt\\",
  mi.\\"ocrStatus\\",
  mi.\\"attempts\\",
  m.\\"channelId\\",
  m.\\"feishuMsgId\\"
FROM \\"MessageImage\\" mi
JOIN \\"Message\\" m ON mi.\\"messageId\\" = m.id
WHERE mi.\\"ocrStatus\\" IN ('pending', 'failed')
ORDER BY m.\\"channelId\\", mi.\\"createdAt\\" ASC
" -A -F '|' '''

    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)

    if result.returncode != 0:
        raise Exception(f"Query failed: {result.stderr}")

    rows = []
    for line in result.stdout.strip().split('\n'):
        if not line or line.startswith('-'):
            continue
        parts = line.split('|')
        if len(parts) >= 8:
            rows.append({
                'id': parts[0].strip(),
                'imageKey': parts[1].strip(),
                'messageId': parts[2].strip(),
                'createdAt': parts[3].strip(),
                'ocrStatus': parts[4].strip(),
                'attempts': parts[5].strip(),
                'channelId': parts[6].strip(),
                'feishuMsgId': parts[7].strip()
            })

    return rows

def main():
    print("="*80)
    print("Re-processing all failed and pending OCR images")
    print("="*80)

    # 1. Query all pending and failed images
    print("\n1️⃣ Querying pending and failed OCR images from database...")

    try:
        rows = query_failed_pending_via_subprocess()
    except Exception as e:
        print(f"❌ Query failed: {e}")
        return 1

    total = len(rows)
    print(f"✅ Found {total} images to reprocess")

    if total == 0:
        print("\n✅ No images to reprocess")
        return 0

    # 2. Group by channel
    print("\n2️⃣ Grouping by channel...")
    by_channel = defaultdict(list)

    for row in rows:
        channel_id = row['channelId']
        if not channel_id:
            continue

        # Use feishuMsgId for lark-cli compatibility
        entry = {
            'id': row['id'],
            'imageKey': row['imageKey'],
            'messageId': row['feishuMsgId'],  # Use feishuMsgId, not database messageId
            'feishuMsgId': row['feishuMsgId'],
            'ocrStatus': row['ocrStatus'],
            'attempts': 0,  # Reset attempts for fresh retry
            'createdAt': row['createdAt'],
        }
        by_channel[channel_id].append(entry)

    channel_count = len(by_channel)
    print(f"✅ Grouped into {channel_count} channels")

    # 3. Write to OCR retry outbox files
    print("\n3️⃣ Writing to OCR retry outbox files...")

    success_count = 0
    error_count = 0

    for channel_id, entries in by_channel.items():
        try:
            save_ocr_retry_outbox(channel_id, entries)
            success_count += len(entries)
            print(f"  ✅ Channel {channel_id[:8]}... : {len(entries)} images")
        except Exception as e:
            error_count += len(entries)
            print(f"  ❌ Channel {channel_id[:8]}... : Error - {e}")

    # 4. Summary
    print("\n" + "="*80)
    print("Summary")
    print("="*80)
    print(f"Total images queued for reprocessing: {success_count}")
    print(f"Total channels affected: {channel_count}")
    print(f"Errors: {error_count}")
    print(f"Outbox files location: {STATE_DIR}")

    # Show channel breakdown
    print("\n📊 Channel breakdown (top 10):")
    for channel_id, entries in sorted(by_channel.items(), key=lambda x: len(x[1]), reverse=True)[:10]:
        print(f"   {channel_id[:16]}... : {len(entries)} images")

    if channel_count > 10:
        print(f"   ... and {channel_count - 10} more channels")

    print("\n" + "="*80)
    print("✅ All OCR entries have been queued for reprocessing")
    print("="*80)
    print("\nNext steps:")
    print("1. The OCR consumer will automatically pick up these entries")
    print("2. Monitor logs with: tail -f logs/ocr_queue_consumer_*.log")
    print("3. Check detailed logs for [OCR][download][START] and [OCR][ingest] tags")

    return 0 if error_count == 0 else 1

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n⚠️ Interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"\n\n❌ Failed: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
