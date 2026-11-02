import base64
import builtins
import io
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import image_meta
import ocr_engine

_REAL_IMPORT = builtins.__import__


def _png_b64(width, height):
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    for y in range(0, height, 240):
        draw.text((20, min(height - 24, y + 20)), f"row {y}", fill="black")
        draw.line((0, y, width, y), fill=(210, 210, 210), width=2)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _import_without_cv2(name, globals=None, locals=None, fromlist=(), level=0):
    if name in ("cv2", "numpy"):
        raise ModuleNotFoundError(f"No module named '{name}'")
    return _REAL_IMPORT(name, globals, locals, fromlist, level)


class OcrLongSplitTests(unittest.TestCase):
    def setUp(self):
        # 走 _ocr_one 路由的用例需要存在 siliconflow 通道槽位，而槽位来自
        # _get_siliconflow_accounts()（读 SILICONFLOW_API_KEYS）。CI runner 上
        # 没有 .env.local，槽位会是 0 个 —— 用例会因为"环境里没有密钥"而失败，
        # 而不是被测逻辑坏了。这里固定成单账号 sf-1，让路由在所有平台可复现。
        self._old_accounts = ocr_engine._get_siliconflow_accounts
        self._old_accounts_cache = ocr_engine._siliconflow_accounts
        self._old_pool = ocr_engine._siliconflow_account_pool
        self._old_key = ocr_engine._siliconflow_api_key
        # 用生产里的构造器造账号，形状与真实账号完全一致（id/name/api_key/...）。
        ocr_engine._get_siliconflow_accounts = lambda: [
            ocr_engine._build_siliconflow_account("sf-1", "unit-test-placeholder")
        ]
        ocr_engine._siliconflow_accounts = None
        ocr_engine._siliconflow_account_pool = None
        ocr_engine._siliconflow_api_key = None

    def tearDown(self):
        ocr_engine._get_siliconflow_accounts = self._old_accounts
        ocr_engine._siliconflow_accounts = self._old_accounts_cache
        ocr_engine._siliconflow_account_pool = self._old_pool
        ocr_engine._siliconflow_api_key = self._old_key
    def test_extreme_long_image_detection(self):
        self.assertTrue(image_meta.is_extreme_long_image(1024, 14038, aspect=6, min_long=3000))
        self.assertFalse(image_meta.is_extreme_long_image(1024, 1800, aspect=6, min_long=3000))

    def test_long_image_segments_are_resized(self):
        old = (
            ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT,
            ocr_engine.OCR_LONG_SPLIT_OVERLAP,
            ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH,
            ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS,
        )
        try:
            ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT = 900
            ocr_engine.OCR_LONG_SPLIT_OVERLAP = 100
            ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH = 600
            ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS = 10
            segments = ocr_engine._iter_long_image_segments(_png_b64(200, 3200))
        finally:
            (
                ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT,
                ocr_engine.OCR_LONG_SPLIT_OVERLAP,
                ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH,
                ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS,
            ) = old

        self.assertGreaterEqual(len(segments), 4)
        for seg_b64, box, meta in segments:
            self.assertTrue(seg_b64)
            self.assertLessEqual(box[3] - box[1], 900)
            self.assertGreaterEqual(meta[0], 600)

    def test_long_image_segments_fallback_to_pil_when_cv2_unavailable(self):
        old = (
            ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT,
            ocr_engine.OCR_LONG_SPLIT_OVERLAP,
            ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH,
            ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS,
        )
        try:
            ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT = 900
            ocr_engine.OCR_LONG_SPLIT_OVERLAP = 100
            ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH = 600
            ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS = 10
            image_b64 = _png_b64(200, 3200)
            with mock.patch("builtins.__import__", side_effect=_import_without_cv2):
                image = ocr_engine._decode_long_image(image_b64)
                segments = ocr_engine._iter_long_image_segments(image_b64)
        finally:
            (
                ocr_engine.OCR_LONG_SPLIT_SEG_HEIGHT,
                ocr_engine.OCR_LONG_SPLIT_OVERLAP,
                ocr_engine.OCR_LONG_SPLIT_TARGET_WIDTH,
                ocr_engine.OCR_LONG_SPLIT_MAX_SEGMENTS,
            ) = old

        self.assertEqual(image["backend"], "pil")
        self.assertGreaterEqual(len(segments), 4)
        for seg_b64, box, meta in segments:
            self.assertTrue(seg_b64)
            self.assertLessEqual(box[3] - box[1], 900)
            self.assertGreaterEqual(meta[0], 600)

    def test_truncated_segment_is_subsplit_before_fallback(self):
        old_one = ocr_engine._ocr_one
        old_min_height = ocr_engine.OCR_LONG_SPLIT_MIN_SUB_HEIGHT
        old_max_depth = ocr_engine.OCR_LONG_SPLIT_MAX_DEPTH
        calls = []

        def fake_ocr_one(args, task_tid=None, ctx=None):
            calls.append(ctx["segment_box"])
            if len(calls) == 1:
                return (args[1], ocr_engine._LONG_SPLIT_TRUNCATED)
            return (args[1], f"text-{len(calls)}")

        try:
            ocr_engine._ocr_one = fake_ocr_one
            ocr_engine.OCR_LONG_SPLIT_MIN_SUB_HEIGHT = 100
            ocr_engine.OCR_LONG_SPLIT_MAX_DEPTH = 2
            image = ocr_engine._decode_long_image(_png_b64(200, 800))
            parts = ocr_engine._ocr_long_segment_with_retry(
                image,
                (0, 0, 200, 800),
                "seg1",
                "msg-1",
                None,
                {"image_key": "img-1"},
                lambda **extra: extra,
                "img-1",
            )
        finally:
            ocr_engine._ocr_one = old_one
            ocr_engine.OCR_LONG_SPLIT_MIN_SUB_HEIGHT = old_min_height
            ocr_engine.OCR_LONG_SPLIT_MAX_DEPTH = old_max_depth

        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(parts, ["text-2", "text-3"])
        self.assertLess(calls[1][3] - calls[1][1], calls[0][3] - calls[0][1])

    def test_long_split_merge_removes_exact_adjacent_overlap(self):
        merged = ocr_engine._merge_segment_texts([
            "第一段\n重复句A\n重复句B",
            "重复句B\n第二段",
        ])

        self.assertEqual(merged, "第一段\n重复句A\n重复句B\n\n第二段")

    def test_long_split_merge_prefers_more_complete_next_boundary_text(self):
        merged = ocr_engine._merge_segment_texts([
            "- Holly RidgeElementary的四八年级老師Shelly York說：“奖金非常好，非常出乎意料，与我们以往的任何东西都非常不同。我們不是為了錢，我们是老師，因為這在我們心中，我們",
            "Holly RidgeElementary的四八年级老师Shelly York说：“奖金非常好，非常出乎意料，与我们以往的任何东西都非常不同。我们不是为了钱，我们是老师，因为这在我们心中，我们在这里是为了孩子。仅仅为了获得额外补偿，它就能让你在明年回去。”",
            "霍利里奇小学四至八年级教师谢莉·约克表示",
        ])

        self.assertNotIn("因為這在我們心中，我們\n\nHolly RidgeElementary", merged)
        self.assertIn("我们在这里是为了孩子。仅仅为了获得额外补偿，它就能让你在明年回去。", merged)
        self.assertIn("霍利里奇小学四至八年级教师谢莉·约克表示", merged)

    def test_long_split_merge_keeps_non_overlapping_neighbors(self):
        merged = ocr_engine._merge_segment_texts([
            "Alpha summary line",
            "Beta follow-up line",
        ])

        self.assertEqual(merged, "Alpha summary line\n\nBeta follow-up line")

    def test_long_split_output_merge_uses_boundary_rescue(self):
        old_rescue = ocr_engine._ocr_long_boundary_rescue_text
        try:
            ocr_engine._ocr_long_boundary_rescue_text = lambda *args, **kwargs: (
                "Holly RidgeElementary的四八年级老师Shelly York说：“奖金非常好，非常出乎意料，与我们以往的任何东西都非常不同。"
                "我们不是为了钱，我们是老师，因为这在我们心中，我们在这里是为了孩子。仅仅为了获得额外补偿，它就能让你在明年回去。”"
            )
            merged = ocr_engine._merge_long_segment_outputs(
                [
                    {
                        "index": "seg1",
                        "box": (0, 0, 800, 1200),
                        "text": "- Holly RidgeElementary的四八年级老師Shelly York說：“奖金非常好，非常出乎意料，与我们以往的任何东西都非常不同。我們不是為了錢，我们是老師，因為這在我們心中，我們",
                    },
                    {
                        "index": "seg2",
                        "box": (0, 1100, 800, 2300),
                        "text": "Holly RidgeElementary的四八年级老师Shelly York说：“奖金非常好，非常出乎意料，与我们以往的任何东西都非常不同。我们不是为了钱，我们是老师，因为这在我们心中，我们在这里是为了孩子。仅仅为了获得额外补偿，它就能让你在明年回去。”\n霍利里奇小学四至八年级教师谢莉·约克表示",
                    },
                ],
                object(),
                "msg-1",
                None,
                {"image_key": "img-1"},
                lambda **extra: extra,
                "img-1",
            )
        finally:
            ocr_engine._ocr_long_boundary_rescue_text = old_rescue

        self.assertIn("我们在这里是为了孩子。仅仅为了获得额外补偿，它就能让你在明年回去。", merged)
        self.assertIn("霍利里奇小学四至八年级教师谢莉·约克表示", merged)
        self.assertNotIn("因為這在我們心中，我們\n\nHolly RidgeElementary", merged)

    def test_merge_adjacent_pair_keeps_boundary_continuation_and_next_unique_lines(self):
        old_rescue = ocr_engine._ocr_long_boundary_rescue_text
        try:
            ocr_engine._ocr_long_boundary_rescue_text = lambda *args, **kwargs: (
                "StartElementary Thomasina Minor said the bonus was shocking.\n"
                "Holly RidgeElementary Shelly York said the bonus was very good and "
                "we are here for the kids and it helps you come back next year.\n"
                "Shelly York translation line"
            )
            pair = ocr_engine._merge_adjacent_segment_pair(
                (
                    "Jones line one\n"
                    "Jones line two\n"
                    "StartElementary Thomasina Minor said the bonus was shocking.\n"
                    "Holly RidgeElementary Shelly York said the bonus was very good and we are here"
                ),
                (
                    "Holly RidgeElementary Shelly York said the bonus was very good and "
                    "we are here for the kids and it helps you come back next year.\n"
                    "Shelly York translation line\n"
                    "Holy Tacos owner Tim and Lindsey Allen said the business grew.\n"
                    "HeBrewsCoffee owners TJ and Kaycie Weed said the customer base expanded."
                ),
                (0, 0, 800, 1200),
                (0, 1100, 800, 2300),
                object(),
                1,
                "msg-1",
                None,
                {"image_key": "img-1"},
                lambda **extra: extra,
                "img-1",
            )
        finally:
            ocr_engine._ocr_long_boundary_rescue_text = old_rescue

        self.assertIsNotNone(pair)
        self.assertIn("Holy Tacos", pair["text"])
        self.assertIn("HeBrewsCoffee", pair["text"])
        self.assertIn("come back next year", pair["text"])
        self.assertNotIn("we are here\nHeBrewsCoffee", pair["text"])

    def test_long_split_output_merge_keeps_non_overlapping_segments(self):
        merged = ocr_engine._merge_long_segment_outputs(
            [
                {"index": "seg1", "box": (0, 0, 800, 1200), "text": "Alpha summary line"},
                {"index": "seg2", "box": (0, 1100, 800, 2300), "text": "Beta follow-up line"},
            ],
            object(),
            "msg-1",
            None,
            {"image_key": "img-1"},
            lambda **extra: extra,
            "img-1",
        )

        self.assertEqual(merged, "Alpha summary line\n\nBeta follow-up line")

    def test_collapse_merged_segment_duplicates_prunes_nearby_fragments(self):
        merged = ocr_engine._collapse_merged_segment_duplicates([
            "Long line about recovery and drawdown management.\n"
            "Recovery and drawdown management.\n"
            "Risk order: structure first, position second, bias third.\n"
            "Risk order: structure first, position second, bias third\n"
            "Trading is like a sport, prepare for the next round.",
        ])

        self.assertIn("Long line about recovery and drawdown management.", merged)
        self.assertNotIn("\nRecovery and drawdown management.\n", f"\n{merged}\n")
        self.assertEqual(merged.count("Risk order: structure first, position second, bias third"), 1)

    def test_siliconflow_paused_returns_none_for_normal_image(self):
        image_b64 = _png_b64(400, 200)
        events = []

        old_has_sf = ocr_engine._has_siliconflow_key_source
        old_has_ai = ocr_engine._has_aistudio_token_source
        old_has_mm = ocr_engine._has_minimax_key_source
        old_wm = ocr_engine._maybe_remove_watermark_for_ocr
        old_pause = ocr_engine._siliconflow_pause_remaining
        old_event = ocr_engine._ocr_event
        old_empty_fallback = ocr_engine.OCR_PRIMARY_EMPTY_FALLBACK
        old_load = ocr_engine._load_runtime_tunables

        try:
            ocr_engine._has_siliconflow_key_source = lambda: True
            ocr_engine._has_aistudio_token_source = lambda: False
            ocr_engine._has_minimax_key_source = lambda: False
            ocr_engine._maybe_remove_watermark_for_ocr = lambda b64, *_args, **_kwargs: (b64, {})
            ocr_engine._siliconflow_pause_remaining = lambda *_args, **_kwargs: (30, "unit-test")
            ocr_engine._ocr_event = lambda event: events.append(event)
            ocr_engine._load_runtime_tunables = lambda: None
            ocr_engine.OCR_PRIMARY_EMPTY_FALLBACK = False

            _msg_id, text = ocr_engine._ocr_one((image_b64, "msg-1"), ctx={"image_key": "img-1"})
        finally:
            ocr_engine._has_siliconflow_key_source = old_has_sf
            ocr_engine._has_aistudio_token_source = old_has_ai
            ocr_engine._has_minimax_key_source = old_has_mm
            ocr_engine._maybe_remove_watermark_for_ocr = old_wm
            ocr_engine._siliconflow_pause_remaining = old_pause
            ocr_engine._ocr_event = old_event
            ocr_engine._load_runtime_tunables = old_load
            ocr_engine.OCR_PRIMARY_EMPTY_FALLBACK = old_empty_fallback

        self.assertEqual(text, ocr_engine._OCR_RETRY_LATER)
        self.assertGreaterEqual(len(events), 1)
        self.assertEqual(events[0]["stage"], "primary")
        self.assertEqual(events[0]["status"], "paused")
        self.assertEqual(events[0]["fallback_reason"], "siliconflow_paused:30s")

    def test_long_split_segment_paused_is_deferred(self):
        image_b64 = _png_b64(400, 200)
        events = []

        old_has_sf = ocr_engine._has_siliconflow_key_source
        old_has_ai = ocr_engine._has_aistudio_token_source
        old_has_mm = ocr_engine._has_minimax_key_source
        old_wm = ocr_engine._maybe_remove_watermark_for_ocr
        old_pause = ocr_engine._siliconflow_pause_remaining
        old_event = ocr_engine._ocr_event
        old_empty_fallback = ocr_engine.OCR_PRIMARY_EMPTY_FALLBACK
        old_load = ocr_engine._load_runtime_tunables

        try:
            ocr_engine._has_siliconflow_key_source = lambda: True
            ocr_engine._has_aistudio_token_source = lambda: False
            ocr_engine._has_minimax_key_source = lambda: False
            ocr_engine._maybe_remove_watermark_for_ocr = lambda b64, *_args, **_kwargs: (b64, {})
            ocr_engine._siliconflow_pause_remaining = lambda *_args, **_kwargs: (30, "unit-test")
            ocr_engine._ocr_event = lambda event: events.append(event)
            ocr_engine._load_runtime_tunables = lambda: None
            ocr_engine.OCR_PRIMARY_EMPTY_FALLBACK = False

            _msg_id, text = ocr_engine._ocr_one(
                (image_b64, "msg-1"),
                ctx={"image_key": "img-1", "long_split_segment": True},
            )
        finally:
            ocr_engine._has_siliconflow_key_source = old_has_sf
            ocr_engine._has_aistudio_token_source = old_has_ai
            ocr_engine._has_minimax_key_source = old_has_mm
            ocr_engine._maybe_remove_watermark_for_ocr = old_wm
            ocr_engine._siliconflow_pause_remaining = old_pause
            ocr_engine._ocr_event = old_event
            ocr_engine._load_runtime_tunables = old_load
            ocr_engine.OCR_PRIMARY_EMPTY_FALLBACK = old_empty_fallback

        self.assertEqual(text, ocr_engine._OCR_RETRY_LATER)
        self.assertGreaterEqual(len(events), 1)
        self.assertEqual(events[0]["stage"], "primary")
        self.assertEqual(events[0]["status"], "paused")

    def test_siliconflow_paused_can_route_to_aistudio_primary(self):
        image_b64 = _png_b64(400, 200)
        events = []

        old_has_sf = ocr_engine._has_siliconflow_key_source
        old_has_ai = ocr_engine._has_aistudio_token_source
        old_has_mm = ocr_engine._has_minimax_key_source
        old_wm = ocr_engine._maybe_remove_watermark_for_ocr
        old_pause = ocr_engine._siliconflow_pause_remaining
        old_event = ocr_engine._ocr_event
        old_load = ocr_engine._load_runtime_tunables
        old_call_ai = ocr_engine._call_aistudio_primary
        old_log = ocr_engine._ocr_log
        old_provider_order = ocr_engine._resolve_primary_provider_order
        old_run_sf = ocr_engine._run_siliconflow_primary

        try:
            ocr_engine._has_siliconflow_key_source = lambda: True
            ocr_engine._has_aistudio_token_source = lambda: True
            ocr_engine._has_minimax_key_source = lambda: False
            ocr_engine._maybe_remove_watermark_for_ocr = lambda b64, *_args, **_kwargs: (b64, {})
            ocr_engine._siliconflow_pause_remaining = lambda *_args, **_kwargs: (30, "unit-test")
            ocr_engine._ocr_event = lambda event: events.append(event)
            ocr_engine._load_runtime_tunables = lambda: None
            ocr_engine._call_aistudio_primary = lambda *_args, **_kwargs: (events.append({"provider": "aistudio", "stage": "primary"}) or "ai-text")
            ocr_engine._ocr_log = lambda *args, **kwargs: None
            ocr_engine._resolve_primary_provider_order = lambda *_args, **_kwargs: ["sf-1", "aistudio"]
            ocr_engine._run_siliconflow_primary = (
                lambda *_args, **_kwargs: (events.append({"provider": "siliconflow", "stage": "primary"}) or ocr_engine._OCR_RETRY_LATER)
            )

            _msg_id, text = ocr_engine._ocr_one((image_b64, "msg-1"), ctx={"image_key": "img-1"})
        finally:
            ocr_engine._has_siliconflow_key_source = old_has_sf
            ocr_engine._has_aistudio_token_source = old_has_ai
            ocr_engine._has_minimax_key_source = old_has_mm
            ocr_engine._maybe_remove_watermark_for_ocr = old_wm
            ocr_engine._siliconflow_pause_remaining = old_pause
            ocr_engine._ocr_event = old_event
            ocr_engine._load_runtime_tunables = old_load
            ocr_engine._call_aistudio_primary = old_call_ai
            ocr_engine._ocr_log = old_log
            ocr_engine._resolve_primary_provider_order = old_provider_order
            ocr_engine._run_siliconflow_primary = old_run_sf

        self.assertEqual(text, "ai-text")
        self.assertEqual([e["provider"] for e in events], ["siliconflow", "aistudio"])
        self.assertEqual(events[1]["stage"], "primary")

    def test_siliconflow_reject_skips_remaining_sf_slots_and_routes_to_aistudio(self):
        image_b64 = _png_b64(400, 200)
        call_order = []

        old_has_sf = ocr_engine._has_siliconflow_key_source
        old_has_ai = ocr_engine._has_aistudio_token_source
        old_has_mm = ocr_engine._has_minimax_key_source
        old_wm = ocr_engine._maybe_remove_watermark_for_ocr
        old_load = ocr_engine._load_runtime_tunables
        old_run_sf = ocr_engine._run_siliconflow_primary
        old_call_ai = ocr_engine._call_aistudio_primary
        old_log = ocr_engine._ocr_log
        old_provider_order = ocr_engine._resolve_primary_provider_order

        try:
            ocr_engine._has_siliconflow_key_source = lambda: True
            ocr_engine._has_aistudio_token_source = lambda: True
            ocr_engine._has_minimax_key_source = lambda: False
            ocr_engine._maybe_remove_watermark_for_ocr = lambda b64, *_args, **_kwargs: (b64, {})
            ocr_engine._load_runtime_tunables = lambda: None
            ocr_engine._run_siliconflow_primary = (
                lambda _b64, _msg_id, _task_tid, _ctx, _base_event, _img_hash, _size_bytes, _w, _h,
                       _channel_name, _chat_id, _image_key, _watermark_fields, preferred_account=None:
                (call_order.append(preferred_account["name"]) or None)
            )
            ocr_engine._call_aistudio_primary = (
                lambda *_args, **_kwargs: (call_order.append("aistudio") or "ai-text")
            )
            ocr_engine._ocr_log = lambda *args, **kwargs: None
            ocr_engine._resolve_primary_provider_order = lambda *_args, **_kwargs: ["sf-1", "sf-2", "aistudio"]

            _msg_id, text = ocr_engine._ocr_one((image_b64, "msg-1"), ctx={"image_key": "img-1"})
        finally:
            ocr_engine._has_siliconflow_key_source = old_has_sf
            ocr_engine._has_aistudio_token_source = old_has_ai
            ocr_engine._has_minimax_key_source = old_has_mm
            ocr_engine._maybe_remove_watermark_for_ocr = old_wm
            ocr_engine._load_runtime_tunables = old_load
            ocr_engine._run_siliconflow_primary = old_run_sf
            ocr_engine._call_aistudio_primary = old_call_ai
            ocr_engine._ocr_log = old_log
            ocr_engine._resolve_primary_provider_order = old_provider_order

        self.assertEqual(text, "ai-text")
        self.assertEqual(call_order, ["sf-1", "aistudio"])

    def test_long_split_partial_merge_is_rejected(self):
        old_iter = ocr_engine._iter_long_image_segments
        old_decode = ocr_engine._decode_long_image
        old_seg = ocr_engine._ocr_long_segment_with_retry
        old_event = ocr_engine._ocr_event
        old_log = ocr_engine._ocr_log
        old_cache_put = ocr_engine._cache_put
        events = []
        ctx = {"image_key": "img-1"}

        try:
            ocr_engine._iter_long_image_segments = lambda _b64: [
                ("seg1", (0, 0, 10, 100), (10, 100, 1)),
                ("seg2", (0, 100, 10, 200), (10, 100, 1)),
                ("seg3", (0, 200, 10, 300), (10, 100, 1)),
                ("seg4", (0, 300, 10, 400), (10, 100, 1)),
            ]
            ocr_engine._decode_long_image = lambda _b64: object()
            ocr_engine._ocr_long_segment_with_retry = (
                lambda _image, _box, idx_tag, *_args, **_kwargs:
                [] if idx_tag in ("seg1", "seg2", "seg3") else ["tail text"]
            )
            ocr_engine._ocr_event = lambda event: events.append(event)
            ocr_engine._ocr_log = lambda *args, **kwargs: None
            ocr_engine._cache_put = lambda *_args, **_kwargs: None

            merged = ocr_engine._ocr_long_image_segments(
                "dummy-b64",
                "msg-1",
                None,
                ctx,
                lambda **extra: extra,
                "hash-1",
                727,
                14358,
            )
        finally:
            ocr_engine._iter_long_image_segments = old_iter
            ocr_engine._decode_long_image = old_decode
            ocr_engine._ocr_long_segment_with_retry = old_seg
            ocr_engine._ocr_event = old_event
            ocr_engine._ocr_log = old_log
            ocr_engine._cache_put = old_cache_put

        self.assertIsNone(merged)
        self.assertTrue(ctx.get("long_split_incomplete"))
        self.assertEqual(events[-1]["status"], "incomplete")
        self.assertEqual(events[-1]["success_segments"], 1)

    def test_long_split_resume_reuses_completed_segments(self):
        old_iter = ocr_engine._iter_long_image_segments
        old_decode = ocr_engine._decode_long_image
        old_seg = ocr_engine._ocr_long_segment_with_retry
        old_merge = ocr_engine._merge_long_segment_outputs
        old_event = ocr_engine._ocr_event
        old_log = ocr_engine._ocr_log
        old_cache_put = ocr_engine._cache_put

        image_key = "img-resume-case"
        progress_path = ocr_engine._long_split_progress_path(image_key, "hash-resume")
        call_order = []
        attempt = {"value": 0}

        def fake_seg(_image, _box, idx_tag, *_args, **_kwargs):
            call_order.append((attempt["value"], idx_tag))
            if attempt["value"] == 0 and idx_tag == "seg2":
                raise ocr_engine._LongSplitRetryLater(idx_tag)
            return [f"text-{idx_tag}"]

        try:
            ocr_engine._clear_long_split_progress(image_key, "hash-resume")
            ocr_engine._iter_long_image_segments = lambda _b64: [
                ("seg1", (0, 0, 10, 100), (10, 100, 1)),
                ("seg2", (0, 100, 10, 200), (10, 100, 1)),
                ("seg3", (0, 200, 10, 300), (10, 100, 1)),
            ]
            ocr_engine._decode_long_image = lambda _b64: object()
            ocr_engine._ocr_long_segment_with_retry = fake_seg
            ocr_engine._merge_long_segment_outputs = (
                lambda outputs, *_args, **_kwargs: "\n".join(item["text"] for item in outputs)
            )
            ocr_engine._ocr_event = lambda _event: None
            ocr_engine._ocr_log = lambda *args, **kwargs: None
            ocr_engine._cache_put = lambda *_args, **_kwargs: None

            first = ocr_engine._ocr_long_image_segments(
                "dummy-b64",
                "msg-1",
                None,
                {"image_key": image_key},
                lambda **extra: extra,
                "hash-resume",
                727,
                14358,
            )
            attempt["value"] = 1
            second = ocr_engine._ocr_long_image_segments(
                "dummy-b64",
                "msg-1",
                None,
                {"image_key": image_key},
                lambda **extra: extra,
                "hash-resume",
                727,
                14358,
            )
        finally:
            ocr_engine._iter_long_image_segments = old_iter
            ocr_engine._decode_long_image = old_decode
            ocr_engine._ocr_long_segment_with_retry = old_seg
            ocr_engine._merge_long_segment_outputs = old_merge
            ocr_engine._ocr_event = old_event
            ocr_engine._ocr_log = old_log
            ocr_engine._cache_put = old_cache_put
            ocr_engine._clear_long_split_progress(image_key, "hash-resume")

        self.assertIsNone(first)
        self.assertEqual(call_order, [(0, "seg1"), (0, "seg2"), (1, "seg2"), (1, "seg3")])
        self.assertEqual(second, "text-seg1\ntext-seg2\ntext-seg3")
        self.assertFalse(progress_path.exists())

    def test_siliconflow_breaker_requires_threshold_within_window(self):
        pauses = []
        now = [1000.0]
        state = {"count": 0, "ts": 0.0, "reason": None}
        old_pause = ocr_engine._pause_siliconflow
        old_threshold = ocr_engine.OCR_SILICONFLOW_BREAKER_THRESHOLD
        old_window = ocr_engine.OCR_SILICONFLOW_BREAKER_WINDOW_SEC
        old_time = ocr_engine._time.time
        old_read = ocr_engine._read_siliconflow_breaker_state
        old_write = ocr_engine._write_siliconflow_breaker_state
        old_reset = ocr_engine._reset_siliconflow_breaker

        try:
            ocr_engine._pause_siliconflow = lambda reason, pause_sec=None, account_id="default": pauses.append((account_id, reason))
            ocr_engine.OCR_SILICONFLOW_BREAKER_THRESHOLD = 3
            ocr_engine.OCR_SILICONFLOW_BREAKER_WINDOW_SEC = 30
            ocr_engine._time.time = lambda: now[0]
            ocr_engine._read_siliconflow_breaker_state = lambda account_id="default": (state["count"], state["ts"], state["reason"])
            ocr_engine._write_siliconflow_breaker_state = (
                lambda count, last_error_ts, reason, account_id="default":
                state.update({"count": count, "ts": last_error_ts, "reason": reason})
            )
            ocr_engine._reset_siliconflow_breaker = lambda account_id="default": state.update({"count": 0, "ts": 0.0, "reason": None})
            ocr_engine._reset_siliconflow_breaker()

            first = ocr_engine._register_siliconflow_breaker_error("http 500")
            second = ocr_engine._register_siliconflow_breaker_error("http 500")
            third = ocr_engine._register_siliconflow_breaker_error("http 500")

            self.assertEqual(first, (False, 1))
            self.assertEqual(second, (False, 2))
            self.assertEqual(third, (True, 3))
            self.assertEqual(len(pauses), 1)
            self.assertEqual(pauses[0][0], "default")
            self.assertEqual(ocr_engine._read_siliconflow_breaker_state(), (0, 0.0, None))
        finally:
            ocr_engine._pause_siliconflow = old_pause
            ocr_engine.OCR_SILICONFLOW_BREAKER_THRESHOLD = old_threshold
            ocr_engine.OCR_SILICONFLOW_BREAKER_WINDOW_SEC = old_window
            ocr_engine._time.time = old_time
            ocr_engine._read_siliconflow_breaker_state = old_read
            ocr_engine._write_siliconflow_breaker_state = old_write
            ocr_engine._reset_siliconflow_breaker = old_reset

    def test_siliconflow_429_pauses_account_immediately(self):
        pauses = []
        now = [1000.0]
        old_time = ocr_engine._time.time
        old_write = ocr_engine._write_siliconflow_pause_state
        old_reset = ocr_engine._reset_siliconflow_breaker
        try:
            ocr_engine._time.time = lambda: now[0]
            ocr_engine._write_siliconflow_pause_state = (
                lambda until_ts, reason, account_id="default": pauses.append(
                    (account_id, int(until_ts - now[0]), reason)
                )
            )
            ocr_engine._reset_siliconflow_breaker = lambda account_id="default": None
            pause_sec = ocr_engine._pause_siliconflow(
                'siliconflow HTTP 429: {"message":"Request was rejected due to rate limiting. Details: TPM limit reached.","data":null}',
                pause_sec=ocr_engine.OCR_SILICONFLOW_429_PAUSE_SEC,
                account_id="sf-a",
            )
        finally:
            ocr_engine._time.time = old_time
            ocr_engine._write_siliconflow_pause_state = old_write
            ocr_engine._reset_siliconflow_breaker = old_reset

        self.assertEqual(pause_sec, ocr_engine.OCR_SILICONFLOW_429_PAUSE_SEC)
        self.assertTrue(ocr_engine._is_siliconflow_rate_limit_error(
            RuntimeError('siliconflow HTTP 429: {"message":"Request was rejected due to rate limiting. Details: TPM limit reached.","data":null}')
        ))
        self.assertEqual(len(pauses), 1)
        self.assertEqual(pauses[0][0], "sf-a")
        self.assertEqual(pauses[0][1], ocr_engine.OCR_SILICONFLOW_429_PAUSE_SEC)

    def test_siliconflow_breaker_window_expiry_resets_streak(self):
        pauses = []
        now = [1000.0]
        state = {"count": 0, "ts": 0.0, "reason": None}
        old_pause = ocr_engine._pause_siliconflow
        old_threshold = ocr_engine.OCR_SILICONFLOW_BREAKER_THRESHOLD
        old_window = ocr_engine.OCR_SILICONFLOW_BREAKER_WINDOW_SEC
        old_time = ocr_engine._time.time
        old_read = ocr_engine._read_siliconflow_breaker_state
        old_write = ocr_engine._write_siliconflow_breaker_state
        old_reset = ocr_engine._reset_siliconflow_breaker

        try:
            ocr_engine._pause_siliconflow = lambda reason, pause_sec=None, account_id="default": pauses.append((account_id, reason))
            ocr_engine.OCR_SILICONFLOW_BREAKER_THRESHOLD = 3
            ocr_engine.OCR_SILICONFLOW_BREAKER_WINDOW_SEC = 30
            ocr_engine._time.time = lambda: now[0]
            ocr_engine._read_siliconflow_breaker_state = lambda account_id="default": (state["count"], state["ts"], state["reason"])
            ocr_engine._write_siliconflow_breaker_state = (
                lambda count, last_error_ts, reason, account_id="default":
                state.update({"count": count, "ts": last_error_ts, "reason": reason})
            )
            ocr_engine._reset_siliconflow_breaker = lambda account_id="default": state.update({"count": 0, "ts": 0.0, "reason": None})
            ocr_engine._reset_siliconflow_breaker()

            self.assertEqual(ocr_engine._register_siliconflow_breaker_error("http 500"), (False, 1))
            now[0] = 1031.0
            self.assertEqual(ocr_engine._register_siliconflow_breaker_error("http 500"), (False, 1))
            self.assertEqual(pauses, [])
        finally:
            ocr_engine._pause_siliconflow = old_pause
            ocr_engine.OCR_SILICONFLOW_BREAKER_THRESHOLD = old_threshold
            ocr_engine.OCR_SILICONFLOW_BREAKER_WINDOW_SEC = old_window
            ocr_engine._time.time = old_time
            ocr_engine._read_siliconflow_breaker_state = old_read
            ocr_engine._write_siliconflow_breaker_state = old_write
            ocr_engine._reset_siliconflow_breaker = old_reset

    def test_siliconflow_success_resets_breaker_streak(self):
        image_b64 = _png_b64(400, 200)
        state = {"count": 0, "ts": 0.0, "reason": None}
        old_has_sf = ocr_engine._has_siliconflow_key_source
        old_has_mm = ocr_engine._has_minimax_key_source
        old_wm = ocr_engine._maybe_remove_watermark_for_ocr
        old_pause = ocr_engine._siliconflow_pause_remaining
        old_call = ocr_engine._call_siliconflow_ocr
        old_event = ocr_engine._ocr_event
        old_load = ocr_engine._load_runtime_tunables
        old_cache_put = ocr_engine._cache_put
        old_rl = ocr_engine._sf_rate_limiter
        old_log = ocr_engine._ocr_log
        old_read = ocr_engine._read_siliconflow_breaker_state
        old_write = ocr_engine._write_siliconflow_breaker_state
        old_reset = ocr_engine._reset_siliconflow_breaker
        breaker_state_after = None

        class _FakeLimiter:
            def acquire(self, reserve):
                return "rid", 0.0

            def reconcile(self, rid, actual_tokens):
                return None

        try:
            state.update({"count": 2, "ts": 1000.0, "reason": "http 500"})
            ocr_engine._has_siliconflow_key_source = lambda: True
            ocr_engine._has_minimax_key_source = lambda: False
            ocr_engine._maybe_remove_watermark_for_ocr = lambda b64, *_args, **_kwargs: (b64, {})
            ocr_engine._siliconflow_pause_remaining = lambda *_args, **_kwargs: (0, None)
            ocr_engine._call_siliconflow_ocr = lambda *_args, **_kwargs: ("hello world", "stop", 1)
            ocr_engine._ocr_event = lambda _event: None
            ocr_engine._load_runtime_tunables = lambda: None
            ocr_engine._cache_put = lambda *_args, **_kwargs: None
            ocr_engine._sf_rate_limiter = _FakeLimiter()
            ocr_engine._ocr_log = lambda *args, **kwargs: None
            ocr_engine._read_siliconflow_breaker_state = lambda account_id="default": (state["count"], state["ts"], state["reason"])
            ocr_engine._write_siliconflow_breaker_state = (
                lambda count, last_error_ts, reason, account_id="default":
                state.update({"count": count, "ts": last_error_ts, "reason": reason})
            )
            ocr_engine._reset_siliconflow_breaker = lambda account_id="default": state.update({"count": 0, "ts": 0.0, "reason": None})

            _msg_id, text = ocr_engine._ocr_one((image_b64, "msg-1"), ctx={"image_key": "img-1"})
            breaker_state_after = ocr_engine._read_siliconflow_breaker_state()
        finally:
            ocr_engine._has_siliconflow_key_source = old_has_sf
            ocr_engine._has_minimax_key_source = old_has_mm
            ocr_engine._maybe_remove_watermark_for_ocr = old_wm
            ocr_engine._siliconflow_pause_remaining = old_pause
            ocr_engine._call_siliconflow_ocr = old_call
            ocr_engine._ocr_event = old_event
            ocr_engine._load_runtime_tunables = old_load
            ocr_engine._cache_put = old_cache_put
            ocr_engine._sf_rate_limiter = old_rl
            ocr_engine._ocr_log = old_log
            ocr_engine._read_siliconflow_breaker_state = old_read
            ocr_engine._write_siliconflow_breaker_state = old_write
            ocr_engine._reset_siliconflow_breaker = old_reset

        self.assertEqual(text, "hello world")
        self.assertEqual(breaker_state_after, (0, 0.0, None))

    def test_siliconflow_account_pool_prefers_unpaused_account(self):
        old_pause = ocr_engine._siliconflow_pause_remaining
        try:
            ocr_engine._siliconflow_pause_remaining = (
                lambda account_id="default": (20, "cooldown") if account_id == "sf-a" else (0, None)
            )
            pool = ocr_engine._SiliconFlowAccountPool([
                {"id": "sf-a", "name": "sf-a", "rate_limiter": ocr_engine._SlidingRateLimiter("sf-a-test")},
                {"id": "sf-b", "name": "sf-b", "rate_limiter": ocr_engine._SlidingRateLimiter("sf-b-test")},
            ])
            account, pause_remaining, pause_reason = pool.acquire_account(2000)
        finally:
            ocr_engine._siliconflow_pause_remaining = old_pause

        self.assertEqual(account["id"], "sf-b")
        self.assertEqual(pause_remaining, 0)
        self.assertIsNone(pause_reason)

    def test_siliconflow_account_pool_prefers_lower_wait_then_lower_inflight(self):
        old_pause = ocr_engine._siliconflow_pause_remaining
        try:
            ocr_engine._siliconflow_pause_remaining = lambda account_id="default": (0, None)

            class _Limiter:
                def __init__(self, wait):
                    self.wait = wait

                def peek_wait(self, reserve):
                    return self.wait

            pool = ocr_engine._SiliconFlowAccountPool([
                {"id": "sf-a", "name": "sf-a", "rate_limiter": _Limiter(0.8), "inflight": 0, "dispatch_count": 0},
                {"id": "sf-b", "name": "sf-b", "rate_limiter": _Limiter(0.2), "inflight": 1, "dispatch_count": 0},
                {"id": "sf-c", "name": "sf-c", "rate_limiter": _Limiter(0.2), "inflight": 0, "dispatch_count": 1},
            ])
            account, _pause_remaining, _pause_reason = pool.acquire_account(2000)
        finally:
            ocr_engine._siliconflow_pause_remaining = old_pause

        self.assertEqual(account["id"], "sf-c")


if __name__ == "__main__":
    unittest.main()
