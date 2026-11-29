import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from channel_config_sync import (
    merge_admin_tasks,
    merge_runtime_task_state,
    write_config_atomic,
)


class ChannelConfigSyncTests(unittest.TestCase):
    def test_web_refresh_updates_active_config_and_detects_noop(self):
        import msgflowtrading

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "sync_config.json"
            config_path.write_text(
                json.dumps({"tasks": [], "global_filters": {"keywords": ["keep"]}}),
                encoding="utf-8",
            )
            response = Mock()
            response.json.return_value = {
                "tasks": [{
                    "channelUuid": "channel-1",
                    "group_name": "Channel One",
                    "init_time": "2026-10-20 00:00:00",
                    "chat_ids": [{"chat_id": "oc_channel_1"}],
                    "webhooks": [],
                    "interval_windows": [],
                    "enable": True,
                    "fail_count": 0,
                    "ocr_enabled": True,
                }]
            }
            response.raise_for_status.return_value = None

            with patch.object(msgflowtrading, "CONFIG_FILE", config_path), patch.object(
                msgflowtrading.requests, "get", return_value=response
            ):
                cfg = {"msgflowweb_ingest_url": "https://msgflow.vip/api/ingest"}
                self.assertTrue(msgflowtrading._refresh_tasks_from_msgflowweb(cfg))
                self.assertFalse(msgflowtrading._refresh_tasks_from_msgflowweb(cfg))

            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["tasks"][0]["chat_ids"], [{"chat_id": "oc_channel_1"}])
            self.assertEqual(saved["global_filters"], {"keywords": ["keep"]})

    def test_admin_tasks_replace_stale_tasks_and_preserve_runtime_failure_state(self):
        config = {
            "global_filters": {"keywords": ["keep"]},
            "tasks": [
                {
                    "channelUuid": "active",
                    "group_name": "old",
                    "fail_count": 10,
                    "enable": False,
                    "keywords": ["@channel-only"],
                },
                {"channelUuid": "removed", "group_name": "removed", "fail_count": 1, "enable": True},
            ],
        }
        result = merge_admin_tasks(config, [
            {
                "channelUuid": "active",
                "group_name": "renamed",
                "init_time": "2026-10-20 00:00:00",
                "chat_ids": [{"chat_id": "oc_active"}],
                "enable": True,
                "fail_count": 0,
                "ocr_enabled": False,
            },
            {
                "channelUuid": "added",
                "group_name": "added",
                "init_time": "2026-10-21 00:00:00",
                "chat_ids": [{"chat_id": "oc_added"}],
            },
        ])

        self.assertEqual([task["channelUuid"] for task in result["tasks"]], ["active", "added"])
        self.assertEqual(result["tasks"][0]["group_name"], "renamed")
        self.assertFalse(result["tasks"][0]["enable"])
        self.assertEqual(result["tasks"][0]["fail_count"], 10)
        self.assertEqual(result["tasks"][0]["keywords"], ["@channel-only"])
        self.assertEqual(result["tasks"][1]["fail_count"], 0)
        self.assertEqual(result["global_filters"], {"keywords": ["keep"]})

    def test_web_task_can_explicitly_replace_runtime_keywords(self):
        config = {"tasks": [{"channelUuid": "active", "keywords": ["old"]}]}

        result = merge_admin_tasks(config, [{
            "channelUuid": "active",
            "group_name": "active",
            "chat_ids": [],
            "keywords": [],
        }])

        self.assertEqual(result["tasks"][0]["keywords"], [])

    def test_runtime_keyword_fallback_is_published_when_web_omits_field(self):
        config = {"tasks": []}
        runtime = {"tasks": [{"channelUuid": "active", "keywords": ["@channel-only"]}]}

        result = merge_admin_tasks(config, [{
            "channelUuid": "active",
            "group_name": "active",
            "chat_ids": [],
        }], runtime_fallback=runtime)

        self.assertEqual(result["tasks"][0]["keywords"], ["@channel-only"])
        self.assertEqual(result["tasks"][0]["fail_count"], 0)

    def test_explicit_empty_web_keywords_override_runtime_fallback(self):
        config = {"tasks": []}
        runtime = {"tasks": [{"channelUuid": "active", "keywords": ["@channel-only"]}]}

        result = merge_admin_tasks(config, [{
            "channelUuid": "active",
            "group_name": "active",
            "chat_ids": [],
            "keywords": [],
        }], runtime_fallback=runtime)

        self.assertEqual(result["tasks"][0]["keywords"], [])

    def test_empty_runtime_keyword_fallback_clears_stale_published_rule(self):
        config = {"tasks": [{"channelUuid": "active", "keywords": ["stale"]}]}
        runtime = {"tasks": [{"channelUuid": "active", "keywords": []}]}

        result = merge_admin_tasks(config, [{
            "channelUuid": "active",
            "group_name": "active",
            "chat_ids": [],
        }], runtime_fallback=runtime)

        self.assertEqual(result["tasks"][0]["keywords"], [])

    def test_duplicate_or_malformed_tasks_are_rejected(self):
        base = {"channelUuid": "same", "group_name": "channel", "chat_ids": []}
        with self.assertRaises(ValueError):
            merge_admin_tasks({}, [base, base])
        with self.assertRaises(ValueError):
            merge_admin_tasks({}, [{"channelUuid": "missing-chat-list", "group_name": "bad"}])

    def test_batch_runtime_save_does_not_restore_stale_channel_configuration(self):
        latest = {
            "tasks": [
                {
                    "channelUuid": "kept",
                    "group_name": "new name",
                    "chat_ids": [{"chat_id": "oc_new"}],
                    "init_time": "2026-10-22 00:00:00",
                    "ocr_enabled": False,
                    "enable": True,
                    "fail_count": 0,
                },
                {"channelUuid": "added", "group_name": "new channel", "chat_ids": []},
            ]
        }
        batch = {
            "tasks": [
                {
                    "channelUuid": "kept",
                    "group_name": "old name",
                    "chat_ids": [{"chat_id": "oc_old"}],
                    "init_time": "2026-10-01 00:00:00",
                    "ocr_enabled": True,
                    "enable": False,
                    "fail_count": 10,
                },
                {"channelUuid": "removed", "enable": True, "fail_count": 0},
            ]
        }

        result = merge_runtime_task_state(latest, batch)
        self.assertEqual([task["channelUuid"] for task in result["tasks"]], ["kept", "added"])
        self.assertEqual(result["tasks"][0]["group_name"], "new name")
        self.assertEqual(result["tasks"][0]["chat_ids"], [{"chat_id": "oc_new"}])
        self.assertEqual(result["tasks"][0]["init_time"], "2026-10-22 00:00:00")
        self.assertFalse(result["tasks"][0]["ocr_enabled"])
        self.assertFalse(result["tasks"][0]["enable"])
        self.assertEqual(result["tasks"][0]["fail_count"], 10)

    def test_config_write_is_readable_as_complete_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sync_config.json"
            expected = {"tasks": [{"group_name": "\u9891\u9053"}]}
            write_config_atomic(path, expected)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)

    def test_runtime_config_has_no_legacy_url_blacklist(self):
        config_path = Path(__file__).resolve().parents[1] / "sync_config.json"
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        filters = config.get("global_filters", {})
        self.assertNotIn("url_patterns", filters)
        self.assertTrue(filters.get("keywords"))


if __name__ == "__main__":
    unittest.main()
