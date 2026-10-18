import json
from pathlib import Path

from lease_lock import chat_file_lock
from state_store import STATE_DIR, atomic_write_json
import ocr_queue_consumer as consumer


TARGET_DATE = "2026-08-14"
BASE_DIR = Path(__file__).parent.resolve()
REPORT_PATH = BASE_DIR / "tmp_state" / f"ocr_drain_report_{TARGET_DATE}.json"
MAX_BATCHES = 20


def count_today_pending():
    total = 0
    by_channel = {}
    for load_fn, prefix in (
        (consumer.load_ocr_retry_outbox, "retry"),
        (consumer.load_ocr_failed_outbox, "failed"),
    ):
        for channel_uuid in consumer.list_ocr_retry_outbox_channels() if prefix == "retry" else consumer.list_ocr_failed_outbox_channels():
            queue = load_fn(channel_uuid)
            count = sum(
                1
                for entry in queue
                if isinstance(entry, dict) and str(entry.get("createdAt") or "").startswith(TARGET_DATE)
            )
            if count:
                total += count
                by_channel[channel_uuid] = by_channel.get(channel_uuid, 0) + count
    return total, by_channel


def main():
    batches = []
    with chat_file_lock(STATE_DIR, consumer.CONSUMER_LOCK_ID) as acquired:
        if not acquired:
            print(f"[drain] lock busy: {consumer.CONSUMER_LOCK_ID}")
            return 1
        for idx in range(1, MAX_BATCHES + 1):
            before_total, before_map = count_today_pending()
            if before_total <= 0:
                break
            processed_main = consumer.drain_ocr_queue_once()
            processed_failed = consumer.drain_failed_ocr_queue_once()
            after_total, after_map = count_today_pending()
            batches.append({
                "batch": idx,
                "before": before_total,
                "processedMain": processed_main,
                "processedFailed": processed_failed,
                "after": after_total,
            })
            atomic_write_json(REPORT_PATH, {"date": TARGET_DATE, "batches": batches})
            print(
                f"[drain] batch={idx} before={before_total} "
                f"processed_main={processed_main} processed_failed={processed_failed} after={after_total}"
            )
            if processed_main + processed_failed <= 0:
                break
    print(json.dumps({"date": TARGET_DATE, "batches": batches}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
