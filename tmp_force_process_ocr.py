#!/usr/bin/env python3
"""
强制处理所有待处理的OCR队列
持续运行直到所有项目处理完成
"""
import sys
import time
import json

sys.path.insert(0, '.')
from state_store import load_ocr_retry_outbox, list_ocr_retry_outbox_channels

def load_channel_map():
    with open('sync_config.json', 'r', encoding='utf-8-sig') as f:
        config = json.load(f)

    channel_map = {}
    for task in config.get('tasks', []):
        channel_uuid = task.get('channelUuid')
        group_name = task.get('group_name')
        if channel_uuid and group_name:
            channel_map[channel_uuid] = group_name
    return channel_map

def get_pending_stats(channel_map):
    channels = list_ocr_retry_outbox_channels()
    stats = {}
    total = 0

    for channel_uuid in channels:
        queue = load_ocr_retry_outbox(channel_uuid)
        if queue:
            name = channel_map.get(channel_uuid, channel_uuid[:20])
            stats[name] = {
                'count': len(queue),
                'oldest': queue[0].get('createdAt', 'unknown'),
                'uuid': channel_uuid
            }
            total += len(queue)

    return stats, total

def main():
    print("=" * 70)
    print("OCR Queue Processing Monitor")
    print("=" * 70)
    print()

    channel_map = load_channel_map()
    initial_stats, initial_total = get_pending_stats(channel_map)

    if initial_total == 0:
        print("✓ No pending OCR items found!")
        return 0

    print(f"Found {initial_total} pending OCR items across {len(initial_stats)} channels:\n")
    for name, data in sorted(initial_stats.items(), key=lambda x: -x[1]['count']):
        print(f"  {name}: {data['count']} items (oldest: {data['oldest'][:19]})")

    print("\n" + "-" * 70)
    print("Monitoring progress... (Press Ctrl+C to stop)")
    print("-" * 70 + "\n")

    last_total = initial_total
    iteration = 0

    try:
        while True:
            iteration += 1
            time.sleep(10)  # Check every 10 seconds

            stats, current_total = get_pending_stats(channel_map)

            if current_total == 0:
                print(f"\n✓ All OCR items processed! ({initial_total} total)")
                break

            if current_total != last_total:
                processed = last_total - current_total
                progress_pct = ((initial_total - current_total) / initial_total * 100)
                print(f"[{time.strftime('%H:%M:%S')}] Processed {processed} items | "
                      f"Remaining: {current_total}/{initial_total} ({progress_pct:.1f}% complete)")

                # Show channel breakdown
                for name, data in sorted(stats.items(), key=lambda x: -x[1]['count']):
                    old_count = initial_stats.get(name, {}).get('count', 0)
                    if old_count > 0:
                        delta = old_count - data['count']
                        if delta > 0:
                            print(f"  ✓ {name}: {data['count']} remaining (processed {delta})")

                last_total = current_total
            elif iteration % 6 == 0:  # Every minute
                print(f"[{time.strftime('%H:%M:%S')}] Still processing... {current_total} items remaining")

    except KeyboardInterrupt:
        print(f"\n\nStopped monitoring. {last_total} items still pending.")
        return 1

    return 0

if __name__ == '__main__':
    sys.exit(main())
