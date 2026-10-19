#!/usr/bin/env python3
"""
Migrate pending OCR images from database to outbox files.

This script fixes the issue where 7,859 pending OCR images exist in the database
but OCR consumers can't process them because the outbox files are empty.
"""

import os
import sys
from pathlib import Path
from collections import defaultdict

# Add current directory to path
sys.path.insert(0, str(Path(__file__).parent))

from state_store import save_ocr_retry_outbox
from database_client import get_db_connection


def migrate_pending_ocr():
    """Migrate all pending OCR images from database to outbox files."""

    print("="*80)
    print("🔄 Migrating Pending OCR Images to Outbox Files")
    print("="*80)

    # Connect to database
    print("\n1️⃣ Connecting to database...")
    conn = get_db_connection()
    cursor = conn.cursor()

    # Query all pending images with their channel info
    print("\n2️⃣ Querying pending OCR images...")
    query = """
        SELECT
            mi.id,
            mi."imageKey",
            mi."messageId",
            mi."createdAt",
            m."channelId",
            m."feishuMsgId"
        FROM "MessageImage" mi
        JOIN "Message" m ON mi."messageId" = m.id
        WHERE mi."ocrStatus" = 'pending'
        ORDER BY mi."createdAt" ASC
    """

    cursor.execute(query)
    rows = cursor.fetchall()

    total = len(rows)
    print(f"✅ Found {total} pending OCR images")

    if total == 0:
        print("\n✅ No pending images to migrate")
        return 0

    # Group by channel
    print("\n3️⃣ Grouping by channel...")
    by_channel = defaultdict(list)

    for row in rows:
        channel_id = row[4]  # channelId
        entry = {
            'imageKey': row[1],
            'messageId': row[2],
            'createdAt': row[3].isoformat() if row[3] else '',
            'feishuMsgId': row[5],
            'attempts': 0,
            'id': row[0]
        }
        by_channel[channel_id].append(entry)

    channel_count = len(by_channel)
    print(f"✅ Grouped into {channel_count} channels")

    # Write to outbox files
    print("\n4️⃣ Writing to outbox files...")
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

    cursor.close()
    conn.close()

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
