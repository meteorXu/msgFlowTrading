import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import msgflowtrading
from poll_tier import (
    DEFAULT_POLL_TIER,
    POLL_TIERS,
    count_tasks_by_tier,
    normalize_poll_tier,
    resolve_poll_tier_intervals,
    task_poll_tier,
)


class PollTierTests(unittest.TestCase):
    def test_known_tiers_are_normalized_case_insensitively(self):
        self.assertEqual(normalize_poll_tier("FAST"), "fast")
        self.assertEqual(normalize_poll_tier(" slow "), "slow")
        self.assertEqual(normalize_poll_tier("normal"), "normal")

    def test_unknown_tier_falls_back_to_normal_instead_of_dropping_the_channel(self):
        """档位写错不应该让频道停止采集 —— 最多是时效差一点。"""
        for bad in (None, "", "urgent", 42, [], {}):
            self.assertEqual(normalize_poll_tier(bad), DEFAULT_POLL_TIER)

    def test_task_tier_reads_poll_tier_field(self):
        self.assertEqual(task_poll_tier({"poll_tier": "fast"}), "fast")
        self.assertEqual(task_poll_tier({}), "normal")
        self.assertEqual(task_poll_tier("not-a-dict"), "normal")

    def test_interval_resolution_prefers_tier_specific_keys(self):
        resolved = resolve_poll_tier_intervals({
            "fetch_interval_seconds": "15",
            "fetch_interval_seconds_fast": "10",
            "fetch_interval_seconds_normal": "60",
            "fetch_interval_seconds_slow": "300",
        })

        self.assertEqual(resolved, {"fast": 10, "normal": 60, "slow": 300})

    def test_interval_resolution_falls_back_to_legacy_global_then_default(self):
        legacy = resolve_poll_tier_intervals({"fetch_interval_seconds": "15"})
        self.assertEqual(legacy, {"fast": 15, "normal": 15, "slow": 15})

        empty = resolve_poll_tier_intervals({})
        self.assertEqual(empty, {"fast": 15, "normal": 60, "slow": 60})

    def test_invalid_interval_values_are_ignored(self):
        resolved = resolve_poll_tier_intervals({
            "fetch_interval_seconds_fast": "0",
            "fetch_interval_seconds_normal": "-5",
            "fetch_interval_seconds_slow": "abc",
            "fetch_interval_seconds": "45",
        })

        self.assertEqual(resolved, {"fast": 45, "normal": 45, "slow": 45})

    def test_counts_only_enabled_tasks(self):
        counts = count_tasks_by_tier([
            {"poll_tier": "fast", "enable": True},
            {"poll_tier": "fast", "enable": False},
            {"poll_tier": "slow"},
            {},
        ])

        self.assertEqual(counts, {"fast": 1, "normal": 1, "slow": 1})


class RunBatchLaneTests(unittest.TestCase):
    """run_batch(lane=...) 只跑该档位的 task，且不改动 task 的原始编号。"""

    def _run_batch(self, lane):
        tasks = [
            {"channelUuid": "c-fast", "group_name": "Fast", "enable": True, "poll_tier": "fast",
             "chat_ids": [{"chat_id": "oc_fast"}], "init_time": "2026-10-12 00:00:00"},
            {"channelUuid": "c-normal", "group_name": "Normal", "enable": True, "poll_tier": "normal",
             "chat_ids": [{"chat_id": "oc_normal"}], "init_time": "2026-10-12 00:00:00"},
            {"channelUuid": "c-slow", "group_name": "Slow", "enable": True, "poll_tier": "slow",
             "chat_ids": [{"chat_id": "oc_slow"}], "init_time": "2026-10-12 00:00:00"},
        ]
        config = {"tasks": tasks, "global_filters": {"keywords": []}}

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "sync_config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")

            seen = {}

            def fake_run_worker(tid, group_name, task, cfg=None, filters=None, notify_user_id=None):
                seen.setdefault("tids", []).append(tid)
                seen.setdefault("names", []).append(group_name)
                return tid, group_name, 0, "__FETCHED__ msg=m1"

            with patch.object(msgflowtrading, "CONFIG_FILE", config_path), \
                 patch.object(msgflowtrading, "STATE_DIR", Path(directory)), \
                 patch.object(msgflowtrading, "run_worker", fake_run_worker), \
                 patch.object(msgflowtrading, "ensure_ocr_queue_consumers", lambda cfg: 0), \
                 patch.object(msgflowtrading, "_run_hourly_admin_ocr_housekeeping", lambda *a, **k: {"skipped": True}), \
                 patch.object(msgflowtrading, "_lark_api_reachable", lambda: (True, "")):
                msgflowtrading.run_batch(60, lane=lane)

            return seen

    def test_lane_filter_selects_only_that_lane(self):
        seen = self._run_batch("fast")
        self.assertEqual(seen["names"], ["Fast"])

        seen = self._run_batch("slow")
        self.assertEqual(seen["names"], ["Slow"])

    def test_lane_filter_preserves_original_task_numbering(self):
        """tid 必须还是原始列表里的下标 —— 更新 fail_count 时靠它回找 task。"""
        seen = self._run_batch("fast")
        self.assertEqual(seen["tids"], [1])

        seen = self._run_batch("slow")
        self.assertEqual(seen["tids"], [3])

    def test_no_lane_runs_everything(self):
        seen = self._run_batch(None)
        self.assertEqual(sorted(seen["names"]), ["Fast", "Normal", "Slow"])


if __name__ == "__main__":
    unittest.main()
