import unittest
from unittest.mock import Mock, patch

import ocr_engine
from ocr_quality import classify_ocr_text


class OcrEngineFallbackTests(unittest.TestCase):
    def test_extract_aistudio_markdown_text_flattens_html_table_for_quality_checks(self):
        result_obj = {
            "result": {
                "layoutParsingResults": [
                    {
                        "markdown": {
                            "text": (
                                "<table border=1>"
                                "<tr><td style='text-align:center'>指标</td><td style='text-align:center'>代码</td><td style='text-align:center'>涨幅</td></tr>"
                                "<tr><td style='text-align:center'>半导体</td><td style='text-align:center'>307903</td><td style='text-align:center'>-6.13%</td></tr>"
                                "<tr><td style='text-align:center'>通信</td><td style='text-align:center'>28672</td><td style='text-align:center'>-2.48%</td></tr>"
                                "</table>"
                            )
                        }
                    }
                ]
            }
        }

        extracted = ocr_engine._extract_aistudio_markdown_text(result_obj)

        self.assertEqual(
            extracted,
            "\n".join([
                "指标 代码 涨幅",
                "半导体 307903 -6.13%",
                "通信 28672 -2.48%",
            ]),
        )
        self.assertEqual(classify_ocr_text(ocr_engine._clean_ocr_text(extracted)), "good")

    @patch("ocr_engine._has_minimax_key_source", return_value=True)
    @patch("ocr_engine._has_aistudio_token_source", return_value=True)
    @patch(
        "ocr_engine._get_siliconflow_accounts",
        return_value=[
            {"id": "sf-1", "name": "sf-1", "api_key": "x"},
            {"id": "sf-2", "name": "sf-2", "api_key": "y"},
            {"id": "sf-3", "name": "sf-3", "api_key": "z"},
        ],
    )
    def test_resolve_primary_provider_order_rotates_start_lane_by_image_key(
        self,
        _mock_sf_accounts,
        _mock_aistudio,
        _mock_minimax,
    ):
        orders = {
            tuple(ocr_engine._resolve_primary_provider_order(
                f"hash-{idx}",
                message_id=f"msg-{idx}",
                ctx={"image_key": f"img-{idx}"},
            ))
            for idx in range(1, 10)
        }
        for order in orders:
            self.assertEqual(set(order), {"sf-1", "sf-2", "sf-3", "aistudio", "minimax"})
        self.assertGreater(len(orders), 1)

    @patch(
        "ocr_engine._get_siliconflow_accounts",
        return_value=[
            {"id": "sf-1", "name": "sf-1", "api_key": "x"},
            {"id": "sf-2", "name": "sf-2", "api_key": "y"},
            {"id": "sf-3", "name": "sf-3", "api_key": "z"},
        ],
    )
    def test_primary_provider_slots_expand_siliconflow_accounts(self, _mock_sf_accounts):
        with patch("ocr_engine._has_aistudio_token_source", return_value=True), patch(
            "ocr_engine._has_minimax_key_source", return_value=True
        ):
            # MiniMax 直连排第一：4~7 秒/张，SiliconFlow 要 80 秒/张。
            self.assertEqual(
                ocr_engine._primary_provider_slots(),
                ["minimax", "sf-1", "sf-2", "sf-3", "aistudio"],
            )

    @patch(
        "ocr_engine._get_siliconflow_accounts",
        return_value=[
            {"id": "sf-1", "name": "sf-1", "api_key": "x"},
            {"id": "sf-2", "name": "sf-2", "api_key": "y"},
            {"id": "sf-3", "name": "sf-3", "api_key": "z"},
        ],
    )
    def test_resolve_primary_provider_order_keeps_minimax_first(self, _mock_sf_accounts):
        """MiniMax 必须是第一顺位 —— 轮转只摊开兜底的那几家。"""
        with patch("ocr_engine._has_aistudio_token_source", return_value=True), patch(
            "ocr_engine._has_minimax_key_source", return_value=True
        ):
            for idx in range(1, 10):
                order = ocr_engine._resolve_primary_provider_order(
                    f"hash-{idx}",
                    message_id=f"msg-{idx}",
                    ctx={"image_key": f"img-{idx}"},
                )
                self.assertEqual(order[0], "minimax")
                self.assertEqual(set(order), {"minimax", "sf-1", "sf-2", "sf-3", "aistudio"})

    def test_minimax_endpoint_rejects_local_proxy(self):
        """本机代理随时会关 —— 端点指向它就换回直连。"""
        self.assertEqual(
            ocr_engine._resolve_minimax_endpoint("http://39.99.128.225:19652/v1/messages"),
            "https://api.minimax.cn/anthropic/v1/messages",
        )
        self.assertEqual(
            ocr_engine._resolve_minimax_endpoint("https://api.minimax.cn/anthropic/v1/messages"),
            "https://api.minimax.cn/anthropic/v1/messages",
        )

    def test_runtime_secrets_from_admin_override_env(self):
        """后台下发的 key / 端点优先于环境变量 —— 管理后台改完立刻生效。"""
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            secrets_file = Path(tmp) / "runtime_secrets.json"
            secrets_file.write_text(json.dumps({
                "minimax_api_key": "sk-from-admin",
                "minimax_ocr_endpoint": "https://api.minimax.cn/anthropic/v1/messages",
            }), encoding="utf-8")

            with patch("ocr_engine.RUNTIME_SECRETS_FILE", secrets_file), patch.object(
                ocr_engine, "_minimax_api_token", None
            ):
                self.assertEqual(ocr_engine._get_minimax_api_token(), "sk-from-admin")
                self.assertEqual(
                    ocr_engine._resolve_minimax_endpoint("http://39.99.128.225:19652/v1/messages"),
                    "https://api.minimax.cn/anthropic/v1/messages",
                )

    def test_runtime_secrets_ignored_when_stale(self):
        """拉取失败时文件会变旧 —— 旧配置不能一直用，但也不能当没有。"""
        import json
        import os
        import tempfile
        import time
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            secrets_file = Path(tmp) / "runtime_secrets.json"
            secrets_file.write_text(json.dumps({"minimax_api_key": "sk-old"}), encoding="utf-8")
            old = time.time() - 10_000
            os.utime(secrets_file, (old, old))

            with patch("ocr_engine.RUNTIME_SECRETS_FILE", secrets_file), patch.object(
                ocr_engine, "_minimax_api_token", None
            ), patch("ocr_engine._read_key_from_env", return_value=("MINIMAX_OCR_API_KEY", "sk-env")):
                self.assertEqual(ocr_engine._get_minimax_api_token(), "sk-env")

    def test_minimax_breaker_drops_it_from_primary_slots_until_success(self):
        """连续失败就把 MiniMax 摘出主路，成功一次再放回来。"""
        ocr_engine._reset_minimax_breaker()
        try:
            for _ in range(3):
                ocr_engine._register_minimax_error("timeout>90s")
            self.assertGreater(ocr_engine._minimax_pause_remaining()[0], 0)
            with patch("ocr_engine._has_aistudio_token_source", return_value=True), patch(
                "ocr_engine._has_minimax_key_source", return_value=True
            ):
                self.assertNotIn("minimax", ocr_engine._primary_provider_slots())
            ocr_engine._reset_minimax_breaker()
            self.assertEqual(ocr_engine._minimax_pause_remaining()[0], 0)
            with patch("ocr_engine._has_aistudio_token_source", return_value=True), patch(
                "ocr_engine._has_minimax_key_source", return_value=True
            ):
                self.assertEqual(ocr_engine._primary_provider_slots()[0], "minimax")
        finally:
            ocr_engine._reset_minimax_breaker()

    def test_minimax_content_rejection_is_permanent_not_retryable(self):
        """内容安全拒绝（1026/sensitive）是永久性的：换供应商，不要回队列重试。"""
        response = Mock()
        response.status_code = 500
        response.text = (
            '{"type":"error","error":{"type":"api_error","message":'
            '"input new_sensitive, messages[0] content[0] image is sensitive, '
            'please check your input (1026)"}}'
        )

        with (
            patch("ocr_engine.requests.post", return_value=response),
            patch("ocr_engine._get_minimax_api_token", return_value="token"),
            patch("ocr_engine._load_runtime_tunables"),
            patch("ocr_engine._ocr_event"),
            patch("ocr_engine._ocr_log") as log,
        ):
            result = ocr_engine._call_minimax_ocr(
                b"\xff\xd8\xff", "msg-1", None, lambda **fields: fields, "test"
            )

        self.assertEqual(result, ocr_engine._OCR_PROVIDER_REJECTED)
        self.assertNotEqual(result, ocr_engine._OCR_RETRY_LATER)
        logged = " ".join(str(call) for call in log.call_args_list)
        self.assertIn("provider_rejected_sensitive", logged)

    def test_content_rejection_detection_only_matches_safety_errors(self):
        self.assertTrue(
            ocr_engine._is_provider_content_rejection(
                RuntimeError("minimax HTTP 500: image is sensitive (1026)")
            )
        )
        self.assertFalse(
            ocr_engine._is_provider_content_rejection(RuntimeError("timeout>90s"))
        )
        self.assertFalse(
            ocr_engine._is_provider_content_rejection(RuntimeError("HTTP 429: rate limited"))
        )

    @patch("ocr_engine._ocr_event")
    @patch("ocr_engine._has_minimax_key_source", return_value=False)
    @patch("ocr_engine._has_aistudio_token_source", return_value=False)
    def test_missing_aistudio_token_returns_none(self, _mock_has_token, _mock_has_minimax, mock_ocr_event):
        result = ocr_engine._fallback_after_primary_failure(
            "YQ==",
            "msg-1",
            None,
            {},
            lambda **fields: fields,
            "hash-1",
            100,
            100,
            "timeout>90s",
        )

        self.assertIsNone(result)
        mock_ocr_event.assert_called_once()

    @patch("ocr_engine._increment_llm_count")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._ocr_event")
    @patch("ocr_engine._load_runtime_tunables")
    @patch("ocr_engine._get_minimax_api_token", return_value="token")
    @patch("ocr_engine.MINIMAX_OCR_ENDPOINT", "http://39.99.128.225:19652/v1/messages")
    @patch("ocr_engine.requests.post")
    def test_call_minimax_ocr_messages_api_base64_encodes_binary_image(
        self,
        mock_post,
        _mock_token,
        _mock_load_runtime_tunables,
        _mock_ocr_event,
        _mock_ocr_log,
        _mock_increment_llm_count,
    ):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "content": [{"type": "text", "text": "hello"}],
            "stop_reason": "end_turn",
        }
        mock_post.return_value = response

        result = ocr_engine._call_minimax_ocr(
            b"\xff\xd8\xff",
            "msg-1",
            None,
            lambda **fields: fields,
            "truncated",
        )

        self.assertEqual(result, "hello")
        headers = mock_post.call_args.kwargs["headers"]
        payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(headers["x-api-key"], "token")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertEqual(
            payload["messages"][0]["content"][0]["source"]["data"],
            "/9j/",
        )

    @patch("ocr_engine._call_minimax_ocr", return_value="minimax text")
    @patch("ocr_engine._call_aistudio_ocr")
    @patch("ocr_engine._has_minimax_key_source", return_value=True)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._load_runtime_tunables")
    def test_failed_queue_uses_minimax_only_lane(
        self,
        _mock_load_runtime_tunables,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_has_minimax,
        mock_aistudio,
        mock_minimax,
    ):
        message_id, text = ocr_engine._ocr_one_minimax_only(("input", "msg-1"), ctx={"image_key": "img-1"})

        self.assertEqual(message_id, "msg-1")
        self.assertEqual(text, "minimax text")
        mock_aistudio.assert_not_called()
        mock_minimax.assert_called_once()
        self.assertEqual(mock_minimax.call_args.args[4], "failed_queue_minimax_only")
        self.assertEqual(mock_minimax.call_args.kwargs["stage"], "failed_queue")

    @patch("ocr_engine._call_minimax_ocr", return_value="minimax text")
    @patch("ocr_engine._has_minimax_key_source", return_value=True)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._load_runtime_tunables")
    def test_failed_queue_batch_uses_minimax_only_worker(
        self,
        _mock_load_runtime_tunables,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_has_minimax,
        mock_minimax,
    ):
        message_id, text = ocr_engine._ocr_one_aistudio_only(("input", "msg-2"), ctx={"image_key": "img-2"})

        self.assertEqual(message_id, "msg-2")
        self.assertEqual(text, "minimax text")
        mock_minimax.assert_called_once()
        self.assertEqual(mock_minimax.call_args.args[4], "failed_queue_minimax_only")
        self.assertEqual(mock_minimax.call_args.kwargs["stage"], "failed_queue")

    @patch("ocr_engine._run_minimax_primary")
    @patch("ocr_engine._run_siliconflow_primary")
    @patch("ocr_engine._run_aistudio_primary", return_value="ai-text")
    @patch("ocr_engine._find_siliconflow_account", return_value=None)
    @patch("ocr_engine._resolve_primary_provider_order", return_value=["aistudio", "sf-1", "minimax"])
    @patch("ocr_engine._maybe_remove_watermark_for_ocr", return_value=("YQ==", {}))
    @patch("ocr_engine._has_siliconflow_key_source", return_value=True)
    @patch("ocr_engine._should_split_long_image", return_value=False)
    @patch("ocr_engine._cache_get", return_value=None)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._load_runtime_tunables")
    def test_main_queue_can_use_aistudio_as_primary_lane(
        self,
        _mock_load_runtime_tunables,
        _mock_ocr_log,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_cache_get,
        _mock_should_split,
        _mock_has_sf,
        _mock_wm,
        _mock_provider_order,
        _mock_find_sf,
        mock_aistudio,
        mock_siliconflow,
        mock_minimax,
    ):
        message_id, text = ocr_engine._ocr_one(("input", "msg-3"), ctx={"image_key": "img-3"})

        self.assertEqual(message_id, "msg-3")
        self.assertEqual(text, "ai-text")
        mock_aistudio.assert_called_once()
        mock_siliconflow.assert_not_called()
        mock_minimax.assert_not_called()

    @patch("ocr_engine._run_aistudio_primary")
    @patch("ocr_engine._run_siliconflow_primary")
    @patch("ocr_engine._run_minimax_primary", return_value="mm-text")
    @patch("ocr_engine._find_siliconflow_account", return_value=None)
    @patch("ocr_engine._resolve_primary_provider_order", return_value=["minimax", "sf-1", "aistudio"])
    @patch("ocr_engine._has_siliconflow_key_source", return_value=False)
    @patch("ocr_engine._should_split_long_image", return_value=False)
    @patch("ocr_engine._cache_get", return_value=None)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._load_runtime_tunables")
    def test_main_queue_can_use_minimax_as_primary_lane(
        self,
        _mock_load_runtime_tunables,
        _mock_ocr_log,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_cache_get,
        _mock_should_split,
        _mock_has_sf,
        _mock_provider_order,
        _mock_find_sf,
        mock_minimax,
        mock_siliconflow,
        mock_aistudio,
    ):
        message_id, text = ocr_engine._ocr_one(("input", "msg-4"), ctx={"image_key": "img-4"})

        self.assertEqual(message_id, "msg-4")
        self.assertEqual(text, "mm-text")
        mock_minimax.assert_called_once()
        mock_siliconflow.assert_not_called()
        mock_aistudio.assert_not_called()

    @patch("ocr_engine._run_minimax_primary")
    @patch("ocr_engine._run_aistudio_primary")
    @patch("ocr_engine._run_siliconflow_primary", return_value="sf-text")
    @patch("ocr_engine._find_siliconflow_account", return_value={"id": "sf-2", "name": "sf-2", "api_key": "y"})
    @patch("ocr_engine._resolve_primary_provider_order", return_value=["sf-2", "aistudio", "minimax"])
    @patch("ocr_engine._maybe_remove_watermark_for_ocr", return_value=("YQ==", {}))
    @patch("ocr_engine._has_siliconflow_key_source", return_value=True)
    @patch("ocr_engine._should_split_long_image", return_value=False)
    @patch("ocr_engine._cache_get", return_value=None)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._load_runtime_tunables")
    def test_main_queue_can_use_specific_siliconflow_account_as_primary_lane(
        self,
        _mock_load_runtime_tunables,
        _mock_ocr_log,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_cache_get,
        _mock_should_split,
        _mock_has_sf,
        _mock_wm,
        _mock_provider_order,
        _mock_find_sf,
        mock_siliconflow,
        mock_aistudio,
        mock_minimax,
    ):
        message_id, text = ocr_engine._ocr_one(("input", "msg-5"), ctx={"image_key": "img-5"})

        self.assertEqual(message_id, "msg-5")
        self.assertEqual(text, "sf-text")
        mock_siliconflow.assert_called_once()
        self.assertEqual(mock_siliconflow.call_args.kwargs["preferred_account"]["name"], "sf-2")
        mock_aistudio.assert_not_called()
        mock_minimax.assert_not_called()


    @patch("ocr_engine._increment_llm_count")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._ocr_event")
    @patch("ocr_engine._load_runtime_tunables")
    @patch("ocr_engine._get_anytokens_api_token", return_value="any-token")
    @patch("ocr_engine.ANYTOKENS_OCR_ENDPOINT", "https://anytokens.test/v1/chat/completions")
    @patch("ocr_engine.ANYTOKENS_OCR_MODEL", "MiniMax-M3.1-Flash")
    @patch("ocr_engine.requests.post")
    def test_call_anytokens_ocr_sends_base64_image_and_parses_content_blocks(
        self,
        mock_post,
        _mock_token,
        _mock_load_runtime_tunables,
        _mock_ocr_event,
        _mock_ocr_log,
        _mock_increment_llm_count,
    ):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "choices": [{
                "message": {"content": [{"type": "text", "text": "MSGFLOW 7391"}]}
            }]
        }
        mock_post.return_value = response

        result = ocr_engine._call_anytokens_ocr(
            b"\xff\xd8\xff",
            "msg-any",
            None,
            lambda **fields: fields,
            "all_primary_providers_failed",
        )

        self.assertEqual(result, "MSGFLOW 7391")
        call = mock_post.call_args
        self.assertEqual(call.args[0], "https://anytokens.test/v1/chat/completions")
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer any-token")
        payload = call.kwargs["json"]
        self.assertEqual(payload["model"], "MiniMax-M3.1-Flash")
        self.assertIn("data:image/jpeg;base64,/9j/", str(payload["messages"]))

    @patch("ocr_engine._increment_llm_count")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._ocr_event")
    @patch("ocr_engine._load_runtime_tunables")
    @patch("ocr_engine._get_anytokens_api_token", return_value="any-token")
    @patch("ocr_engine.ANYTOKENS_OCR_MODEL", "deepseek-v4-pro")
    @patch("ocr_engine.requests.post")
    def test_call_anytokens_ocr_refuses_text_only_model(
        self,
        mock_post,
        _mock_token,
        _mock_load_runtime_tunables,
        _mock_ocr_event,
        _mock_ocr_log,
        _mock_increment_llm_count,
    ):
        result = ocr_engine._call_anytokens_ocr(
            b"\xff\xd8\xff",
            "msg-any",
            None,
            lambda **fields: fields,
            "all_primary_providers_failed",
        )
        self.assertIsNone(result)
        mock_post.assert_not_called()

    def test_vision_model_registry_matches_web_capabilities(self):
        for model in [
            "MiniMax-M3",
            "MiniMax-M3.1-Flash",
            "MiniMax-M4",
            "deepseek-v4-flash",
            "deepseek-v4.1-flash",
            "deepseek-v4.1-flash-1017",
            "glm-5.3-flash",
            "glm-5.4",
            "kimi-k3",
            "kimi-k3.1-pro",
            "minimax-m3",
            "minimax-m3.1-flash",
            "minimax-m4",
            "qwen3.8-max",
            "qwen4-max",
            "hy4std",
        ]:
            self.assertTrue(ocr_engine._is_vision_model(model), model)
        for model in ["deepseek-v4-pro", "glm-5.3", "deepseek-flash"]:
            self.assertFalse(ocr_engine._is_vision_model(model), model)

    @patch("ocr_engine._call_anytokens_ocr", return_value="anytokens text")
    @patch("ocr_engine._run_minimax_primary", return_value=None)
    @patch("ocr_engine._run_aistudio_primary", return_value=None)
    @patch("ocr_engine._run_siliconflow_primary", return_value=None)
    @patch("ocr_engine._find_siliconflow_account", return_value=None)
    @patch("ocr_engine._resolve_primary_provider_order", return_value=["minimax", "aistudio", "sf-1"])
    @patch("ocr_engine._has_siliconflow_key_source", return_value=False)
    @patch("ocr_engine._should_split_long_image", return_value=False)
    @patch("ocr_engine._cache_get", return_value=None)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._load_runtime_tunables")
    def test_main_queue_falls_back_to_anytokens_after_all_primary_providers_fail(
        self,
        _mock_load_runtime_tunables,
        _mock_ocr_log,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_cache_get,
        _mock_should_split,
        _mock_has_sf,
        _mock_provider_order,
        _mock_find_sf,
        mock_siliconflow,
        mock_aistudio,
        mock_minimax,
        mock_anytokens,
    ):
        message_id, text = ocr_engine._ocr_one(("input", "msg-any-main"), ctx={"image_key": "img-any-main"})
        self.assertEqual(message_id, "msg-any-main")
        self.assertEqual(text, "anytokens text")
        mock_minimax.assert_called_once()
        mock_anytokens.assert_called_once()

    @patch("ocr_engine._call_anytokens_ocr", return_value="anytokens no-primary text")
    @patch("ocr_engine._resolve_primary_provider_order", return_value=[])
    @patch("ocr_engine._should_split_long_image", return_value=False)
    @patch("ocr_engine._cache_get", return_value=None)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._ocr_log")
    @patch("ocr_engine._load_runtime_tunables")
    def test_main_queue_uses_anytokens_when_no_primary_provider_is_available(
        self,
        _mock_load_runtime_tunables,
        _mock_ocr_log,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_cache_get,
        _mock_should_split,
        _mock_provider_order,
        mock_anytokens,
    ):
        message_id, text = ocr_engine._ocr_one(("input", "msg-any-no-primary"), ctx={"image_key": "img-any-no-primary"})
        self.assertEqual(message_id, "msg-any-no-primary")
        self.assertEqual(text, "anytokens no-primary text")
        mock_anytokens.assert_called_once()

    @patch("ocr_engine._call_anytokens_ocr", return_value="anytokens failed-queue text")
    @patch("ocr_engine._has_minimax_key_source", return_value=False)
    @patch("ocr_engine._image_meta", return_value=(3, 100, 200))
    @patch("ocr_engine._image_sha256", return_value="abc123")
    @patch("ocr_engine._resolve_b64", return_value="YQ==")
    @patch("ocr_engine._load_runtime_tunables")
    def test_failed_queue_falls_back_to_anytokens_without_minimax_key(
        self,
        _mock_load_runtime_tunables,
        _mock_resolve_b64,
        _mock_sha,
        _mock_meta,
        _mock_has_minimax,
        mock_anytokens,
    ):
        message_id, text = ocr_engine._ocr_one_minimax_only(
            ("input", "msg-any-queue"), ctx={"image_key": "img-any-queue"}
        )
        self.assertEqual(message_id, "msg-any-queue")
        self.assertEqual(text, "anytokens failed-queue text")
        mock_anytokens.assert_called_once()

if __name__ == "__main__":
    unittest.main()
