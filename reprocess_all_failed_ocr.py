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

# Add current directory to path
sys.path.insert(0, str(Path(__file__).parent))

from state_store import STATE_DIR
from worker_ocr_outbox import save_ocr_retry_outbox

# Database connection
DATABASE_URL = os.environ.get('DATABASE_URL', 'postgresql://msgflow:msgflow@localhost:5432/msgflow')

def get_db_connection():
    """Get database connection using psycopg2."""
    try:
        import psycopg2
        return psycopg2.connect(DATABASE_URL)
    except ImportError:
        print("❌ psycopg2 not installed")
        return None

def main():
    print("="*80)
    print("Re-processing all failed and pending OCR images")
    print("="*80)

    # Connect to database
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. Query all pending and failed images
    print("\n1️⃣ Querying pending and failed OCR images from database...")
    query = """
        SELECT
            mi."id",
            mi."imageKey",
            mi."messageId",
            mi."feishuMsgId",
            mi."ocrStatus",
            mi."attempts",
            mi."createdAt",
            m."channelId"
        FROM "MessageImage" mi
        JOIN "Message" m ON mi."messageId" = m.id
        WHERE mi."ocrStatus" IN ('pending', 'failed')
        ORDER BY m."channelId", mi."createdAt"
    """

    cursor.execute(query)
    rows = cursor.fetchall()

    print(f"✅ Found {len(rows)} images to reprocess")
    print(f"   - Grouping by channel...")

    # 2. Group by channel
    by_channel = {}
    for row in rows:
        img_id, img_key, msg_id, feishu_msg_id, status, attempts, created_at, channel_id = row

        if not channel_id:
            continue

        if channel_id not in by_channel:
            by_channel[channel_id] = []

        by_channel[channel_id].append({
            "id": img_id,
            "imageKey": img_key,
            "messageId": feishu_msg_id,  # Use feishuMsgId for OCR pipeline
            "feishuMsgId": feishu_msg_id,
            "ocrStatus": status,
            "attempts": attempts or 0,
            "createdAt": str(created_at),
        })

    print(f"✅ Grouped into {len(by_channel)} channels")

    # 3. Write to OCR retry outbox files
    print("\n2️⃣ Writing to OCR retry outbox files...")

    total_written = 0
    for channel_id, entries in by_channel.items():
        print(f"   - Channel {channel_id}: {len(entries)} images")

        # Reset attempts to 0 for fresh retry
        for entry in entries:
            entry["attempts"] = 0

        # Save to retry outbox
        save_ocr_retry_outbox(channel_id, entries)
        total_written += len(entries)

        print(f"     ✅ Wrote {len(entries)} entries to ocr_retry_outbox_{channel_id}.json")

    # 4. Summary
    print("\n" + "="*80)
    print("Summary")
    print("="*80)
    print(f"Total images queued for reprocessing: {total_written}")
    print(f"Total channels affected: {len(by_channel)}")
    print(f"Outbox files location: {STATE_DIR}")

    # Show channel breakdown
    print("\n📊 Channel breakdown:")
    for channel_id, entries in sorted(by_channel.items(), key=lambda x: len(x[1]), reverse=True)[:10]:
        print(f"   {channel_id}: {len(entries)} images")

    if len(by_channel) > 10:
        print(f"   ... and {len(by_channel) - 10} more channels")

    print("\n" + "="*80)
    print("✅ All OCR entries have been queued for reprocessing")
    print("="*80)
    print("\nNext steps:")
    print("1. The OCR consumer will automatically pick up these entries")
    print("2. Monitor logs with: journalctl -u msgflow-dynamic-worker -f | grep OCR")
    print("3. Check detailed logs in: logs/ocr_queue_consumer_*.log")

    cursor.close()
    conn.close()

if __name__ == "__main__":
    main()
