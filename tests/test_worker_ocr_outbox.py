import unittest

from worker_ocr_outbox import (
    enqueue_ocr_retry_entries,
    filter_terminal_ocr_entries,
    merge_ocr_retry_entries,
    ocr_retry_entry_key,
    save_ocr_retry_outbox_preserving_new,
)


class WorkerOcrOutboxTests(unittest.TestCase):
    def test_ocr_retry_entry_key_ignores_invalid_entries(self):
        self.assertIsNone(ocr_retry_entry_key(None))
        self.assertIsNone(ocr_retry_entry_key({"feishuMsgId": "msg-1"}))
        self.assertEqual(ocr_retry_entry_key({"imageKey": "img-1"}), "img-1")

    def test_merge_ocr_retry_entries_preserves_first_seen_order_and_overlays_later_fields(self):
        merged = merge_ocr_retry_entries(
            [
                {"imageKey": "img-1", "attempts": 1, "content": "old"},
                {"imageKey": "img-2", "attempts": 0},
                {"missing": "skip"},
            ],
            [
                {"imageKey": "img-1", "attempts": 2},
                {"imageKey": "img-3", "attempts": 0},
            ],
        )

        self.assertEqual([entry["imageKey"] for entry in merged], ["img-1", "img-2", "img-3"])
        self.assertEqual(merged[0], {"imageKey": "img-1", "attempts": 2, "content": "old"})

    def test_enqueue_ocr_retry_entries_dedupes_by_image_key(self):
        saved = []

        def load(_channel_uuid):
            return [{"imageKey": "img-1", "attempts": 0, "content": "old"}]

        def save(_channel_uuid, entries):
            saved.extend(entries)

        result = enqueue_ocr_retry_entries(
            "channel-1",
            [
                {"imageKey": "img-1", "attempts": 1},
                {"imageKey": "img-2", "attempts": 0},
                {"missing": "skip"},
            ],
            load,
            save,
        )

        self.assertEqual(result, {"added": 1, "pending": 2})
        self.assertEqual([entry["imageKey"] for entry in saved], ["img-1", "img-2"])
        self.assertEqual(saved[0], {"imageKey": "img-1", "attempts": 1, "content": "old"})

    def test_save_ocr_retry_outbox_preserves_entries_queued_during_failed_batch(self):
        original = [
            {"imageKey": "old-1", "attempts": 0},
            {"imageKey": "old-2", "attempts": 0},
        ]
        latest = original + [
            {"imageKey": "new-1", "attempts": 0},
            {"imageKey": "new-2", "attempts": 0},
        ]
        saved = []

        result = save_ocr_retry_outbox_preserving_new(
            "channel-1",
            original,
            original,
            lambda _channel_uuid: latest,
            lambda _channel_uuid, entries: saved.extend(entries),
        )

        self.assertEqual(result["preserved"], 2)
        self.assertEqual([entry["imageKey"] for entry in saved], ["old-1", "old-2", "new-1", "new-2"])

    def test_save_ocr_retry_outbox_drops_processed_entries_but_preserves_new_entries(self):
        original = [
            {"imageKey": "done-1", "attempts": 0},
            {"imageKey": "retry-1", "attempts": 0},
        ]
        latest = original + [{"imageKey": "new-1", "attempts": 0}]
        desired = [{"imageKey": "retry-1", "attempts": 1}]
        saved = []

        save_ocr_retry_outbox_preserving_new(
            "channel-1",
            original,
            desired,
            lambda _channel_uuid: latest,
            lambda _channel_uuid, entries: saved.extend(entries),
        )

        self.assertEqual([entry["imageKey"] for entry in saved], ["retry-1", "new-1"])
        self.assertEqual(saved[0]["attempts"], 1)


if __name__ == "__main__":
    unittest.main()


class TerminalOcrEntryTests(unittest.TestCase):
    """The images that are gone at the source must not be queued again."""

    def setUp(self):
        import worker_ocr_outbox

        worker_ocr_outbox._TERMINAL_IMAGE_KEYS.clear()
        self.module = worker_ocr_outbox

    def test_entries_of_a_deleted_image_are_dropped(self):
        calls = []

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {"terminalImageKeys": ["img-gone"]}

        class Session:
            @staticmethod
            def post(url, headers=None, json=None, timeout=None):
                calls.append((url, json))
                return Response()

        entries = [
            {"imageKey": "img-gone", "attempts": 0},
            {"imageKey": "img-alive", "attempts": 0},
        ]
        kept = filter_terminal_ocr_entries(
            entries, "https://example.test", "token", session=Session()
        )

        self.assertEqual([entry["imageKey"] for entry in kept], ["img-alive"])
        self.assertEqual(calls[0][0], "https://example.test/api/internal/ocr-terminal-keys")
        self.assertEqual(sorted(calls[0][1]["imageKeys"]), ["img-alive", "img-gone"])

    def test_the_answer_is_remembered(self):
        calls = []

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {"terminalImageKeys": ["img-gone"]}

        class Session:
            @staticmethod
            def post(url, headers=None, json=None, timeout=None):
                calls.append(json)
                return Response()

        filter_terminal_ocr_entries(
            [{"imageKey": "img-gone"}], "https://example.test", "token", session=Session()
        )
        kept = filter_terminal_ocr_entries(
            [{"imageKey": "img-gone"}], "https://example.test", "token", session=Session()
        )

        self.assertEqual(kept, [])
        # The second call did not ask again: the picture is still gone.
        self.assertEqual(len(calls), 1)

    def test_a_failing_lookup_keeps_the_entries(self):
        class Session:
            @staticmethod
            def post(url, headers=None, json=None, timeout=None):
                raise RuntimeError("network down")

        entries = [{"imageKey": "img-1"}]
        kept = filter_terminal_ocr_entries(
            entries, "https://example.test", "token", session=Session()
        )

        self.assertEqual(kept, entries)
