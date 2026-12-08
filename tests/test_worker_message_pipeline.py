import re
import unittest

from worker_message_pipeline import (
    build_baidu_pan_notify_text,
    build_failed_ocr_retry_entries,
    strip_inline_image_placeholders,
    build_final_message_text,
    build_image_ingest_entries,
    build_message_ingest_payload,
    contains_baidu_pan_content,
    contains_vip_publish_group_content,
    collect_ingest_links,
    has_structured_message_payload,
    message_created_at_iso,
    message_has_time_head,
    message_matches_filter_content,
    should_discard_empty_clean_message,
    should_skip_empty_raw_message,
    TEXT_SELF_SUFFICIENT_PATTERNS,
    text_self_sufficient,
    is_feishu_placeholder,
    normalize_image_placeholder_text,
)
from content_filter import clean_text, contains_any_keyword
from ocr_image_pipeline import LEGACY_IMAGE_PLACEHOLDER, image_ingest_entry


class WorkerMessagePipelineTests(unittest.TestCase):
    def test_channel_blacklist_keyword_match_supports_literals_and_regexes(self):
        self.assertTrue(contains_any_keyword("活动通知 @修仙之路 心魔渊", ["@修仙之路"]))
        self.assertTrue(contains_any_keyword("下载第 42 集", [r"regex:\d+"]))
        self.assertTrue(contains_any_keyword("ABC 正文", "ABC"))
        self.assertFalse(contains_any_keyword("正常观点", ["@修仙之路"]))

    def test_image_placeholder_is_detected_only_when_the_whole_text_is_placeholder(self):
        self.assertTrue(is_feishu_placeholder("图片"))
        self.assertTrue(is_feishu_placeholder("\n 图片 \n"))
        self.assertTrue(is_feishu_placeholder("【群主】：图片"))
        self.assertFalse(is_feishu_placeholder("【群主】：图片\n真实正文"))
        self.assertFalse(is_feishu_placeholder("图片内容见下方"))

    def test_standalone_image_placeholder_is_cleared_without_removing_prose(self):
        self.assertEqual(normalize_image_placeholder_text(" 图片\n"), "")
        self.assertEqual(normalize_image_placeholder_text("【群主】：图片\nOCR正文"), "OCR正文")
        self.assertEqual(normalize_image_placeholder_text("OCR正文\n【来源】：图片"), "OCR正文")
        self.assertEqual(normalize_image_placeholder_text("博主说：图片\nOCR正文"), "OCR正文")
        self.assertEqual(normalize_image_placeholder_text("图片]图片\nOCR正文"), "OCR正文")
        self.assertEqual(normalize_image_placeholder_text("图片内容见下方"), "图片内容见下方")

    def test_image_placeholder_payload_keeps_image_pending_with_empty_content(self):
        content = normalize_image_placeholder_text("图片")
        payload, _, _ = build_message_ingest_payload(
            "msg-image-placeholder",
            content,
            "1793010000000",
            ["img-placeholder"],
            True,
            {"img-placeholder": None},
            [],
        )

        self.assertEqual(payload["content"], "")
        self.assertEqual(
            payload["images"],
            [{"imageKey": "img-placeholder", "ocrText": "", "ocrStatus": "pending"}],
        )

    def test_build_final_message_text_omits_image_placeholder_when_no_text(self):
        self.assertEqual(build_final_message_text("", ["img-1"], {"img-1": None}), "")

    def test_build_final_message_text_appends_meaningful_ocr(self):
        self.assertEqual(
            build_final_message_text("正文", ["img-1"], {"img-1": "OCR文本"}),
            "正文\nOCR文本",
        )

    def test_build_final_message_text_preserves_block_boundaries(self):
        raw = "speaker one\nprose one\n\nspeaker two\nprose two"
        ocr = "ocr header\nocr prose\n\nocr next\nocr next prose"
        self.assertEqual(
            build_final_message_text(raw, ["img-1"], {"img-1": ocr}),
            raw + "\n" + ocr,
        )

    def test_build_final_message_text_ignores_legacy_image_placeholder(self):
        self.assertEqual(
            build_final_message_text("正文", ["img-1"], {"img-1": LEGACY_IMAGE_PLACEHOLDER}),
            "正文",
        )

    def test_collect_ingest_links_preserves_raw_and_adds_clean_text_links(self):
        links, clean_count = collect_ingest_links(
            [{"url": "https://blocked.example/a", "fetchStatus": "skipped"}],
            "正文 https://kept.example/b",
        )

        self.assertEqual(clean_count, 1)
        self.assertEqual(
            [link["url"] for link in links],
            ["https://blocked.example/a", "https://kept.example/b"],
        )

    def test_same_url_in_a_later_message_is_preserved(self):
        raw_links = [{"url": "https://example.com/share", "fetchStatus": "skipped"}]

        first, _ = collect_ingest_links(raw_links, "")
        later, _ = collect_ingest_links(raw_links, "")

        self.assertEqual(first, later)

    def test_all_links_are_preserved_including_short_links(self):
        """ingest 一律保留所有链接 —— 网盘、短链、任意域名都不筛。"""
        original = (
            "正文 https://pan.baidu.com/s/abc123 "
            "https://blocked.example/remove https://bit.ly/short"
        )
        cleaned = clean_text(original)
        links, _ = collect_ingest_links(
            [
                {"url": "https://pan.baidu.com/s/abc123"},
                {"url": "https://blocked.example/remove"},
            ],
            cleaned,
        )

        self.assertIn("https://pan.baidu.com/s/abc123", cleaned)
        self.assertIn("https://blocked.example/remove", cleaned)
        self.assertIn("https://bit.ly/short", cleaned)
        self.assertEqual(
            [item["url"] for item in links],
            [
                "https://pan.baidu.com/s/abc123",
                "https://blocked.example/remove",
                "https://bit.ly/short",
            ],
        )

    def test_build_image_ingest_entries_marks_pending_when_retry_enabled(self):
        self.assertEqual(
            build_image_ingest_entries(["img-1"], True, {"img-1": "OCR文本"}),
            [{"imageKey": "img-1", "ocrText": "", "ocrStatus": "pending"}],
        )

    def test_build_image_ingest_entries_does_not_store_placeholder_when_retry_disabled(self):
        self.assertEqual(
            build_image_ingest_entries(["img-1"], False, {"img-1": None}),
            [{"imageKey": "img-1", "ocrText": "", "ocrStatus": "failed"}],
        )

    def test_build_message_ingest_payload_uses_feishu_create_time_and_structured_payload(self):
        payload, created_at_iso, image_entries = build_message_ingest_payload(
            "msg-1",
            "正文",
            "1719123456789",
            ["img-1"],
            True,
            {"img-1": None},
            [{"url": "https://example.com", "fetchStatus": "skipped"}],
        )

        self.assertEqual(created_at_iso, "2024-06-23T06:17:36Z")
        self.assertEqual(image_entries, [{"imageKey": "img-1", "ocrText": "", "ocrStatus": "pending"}])
        self.assertEqual(payload["feishuMsgId"], "msg-1")
        self.assertEqual(payload["createdAt"], created_at_iso)
        self.assertEqual(payload["images"], image_entries)
        self.assertEqual(payload["links"][0]["url"], "https://example.com")

    def test_card_local_time_overrides_feishu_time_for_database_created_at(self):
        payload, created_at_iso, _image_entries = build_message_ingest_payload(
            "msg-card-time",
            "格兰投研\n指数观点",
            "1793010000000",
            [],
            False,
            {},
            [],
            card_time="2026-10-26 13:37:04",
        )

        self.assertEqual(created_at_iso, "2026-10-26T05:37:04Z")
        self.assertEqual(payload["createdAt"], "2026-10-26T05:37:04Z")
        self.assertEqual(payload["content"], "格兰投研\n指数观点")

    def test_invalid_card_time_falls_back_to_feishu_create_time(self):
        self.assertEqual(
            message_created_at_iso(
                "1719123456789",
                card_time="2026-02-30 13:37:04",
            ),
            "2024-06-23T06:17:36Z",
        )

    def test_build_message_ingest_payload_falls_back_to_now_for_invalid_create_time(self):
        payload, created_at_iso, _image_entries = build_message_ingest_payload(
            "msg-1",
            "正文",
            "",
            [],
            False,
            {},
            [],
            now_seconds=1719123456,
        )

        self.assertEqual(created_at_iso, "2024-06-23T06:17:36Z")
        self.assertEqual(payload["createdAt"], created_at_iso)
        self.assertNotIn("images", payload)
        self.assertNotIn("links", payload)

    def test_image_ingest_entry_treats_legacy_placeholder_as_failed(self):
        self.assertEqual(
            image_ingest_entry("img-1", LEGACY_IMAGE_PLACEHOLDER),
            {"imageKey": "img-1", "ocrText": "", "ocrStatus": "failed"},
        )

    def test_build_failed_ocr_retry_entries_skips_self_sufficient_text(self):
        entries, skipped = build_failed_ocr_retry_entries(
            "msg-1",
            ["img-1"],
            {"img-1": None},
            "提取码 1234 https://example.com",
            "2026-06-19T01:02:03Z",
            True,
            lambda _content: True,
        )

        self.assertEqual(entries, [])
        self.assertEqual(skipped, 1)

    def test_build_failed_ocr_retry_entries_keeps_images_of_multi_image_messages(self):
        """多图消息里，正文带链接不代表图里的内容也在正文里 —— 图照常要认。

        2026-11-30：一条消息带两张图（一张已删除的旧图 + 一张内容截图），
        正文带链接 → 两张图都被跳过 → 内容截图永远没被识别，库里一直 pending。
        """
        entries, skipped = build_failed_ocr_retry_entries(
            "msg-multi",
            ["img-old", "img-shot"],
            {"img-old": None, "img-shot": None},
            "提取码 1234 https://example.com",
            "2026-06-19T01:02:03Z",
            True,
            lambda _content: True,
        )

        self.assertEqual([entry["imageKey"] for entry in entries], ["img-old", "img-shot"])
        self.assertEqual(skipped, 0)

    def test_strip_inline_image_placeholders_removes_trailing_marker_only_with_images(self):
        """行尾的「图片」是飞书的图片占位符 —— 但只有这条消息确实带图时才删。"""
        self.assertEqual(
            strip_inline_image_placeholders("荷兰首相称出口限制图片", True),
            "荷兰首相称出口限制",
        )
        # 不带图 → 正常中文里的「图片」不动
        self.assertEqual(
            strip_inline_image_placeholders("他给我发了一张图片", False),
            "他给我发了一张图片",
        )
        # 带图但有量词搭配 → 仍然不动
        self.assertEqual(
            strip_inline_image_placeholders("他给我发了一张图片", True),
            "他给我发了一张图片",
        )

    def test_build_failed_ocr_retry_entries_queues_placeholder_image_without_body_text(self):
        entries, skipped = build_failed_ocr_retry_entries(
            "om_placeholder",
            ["img_v3_placeholder"],
            {"img_v3_placeholder": None},
            "",
            "2026-10-22T05:00:00Z",
            True,
        )

        self.assertEqual(skipped, 0)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["feishuMsgId"], "om_placeholder")
        self.assertEqual(entries[0]["imageKey"], "img_v3_placeholder")
        self.assertEqual(entries[0]["content"], "")

    def test_text_self_sufficient_requires_length_and_info_pattern(self):
        self.assertFalse(text_self_sufficient("https://a.co"))
        self.assertFalse(text_self_sufficient("这是一段足够长但没有关键信息的文本"))
        self.assertTrue(text_self_sufficient("提取码 1234 请及时保存并使用"))
        self.assertTrue(text_self_sufficient("本次分享文件请前往网盘查看和下载内容"))
        self.assertTrue(text_self_sufficient("密码：abc123 请妥善保管并尽快使用"))
        self.assertTrue(text_self_sufficient("扫描二维码即可查看完整内容并获取详细说明"))
        self.assertFalse(text_self_sufficient("鎻愬彇鐮?1234 请及时保存并使用"))

    def test_text_self_sufficient_patterns_are_valid_regexes(self):
        for pattern in TEXT_SELF_SUFFICIENT_PATTERNS:
            re.compile(pattern)

    def test_message_has_time_head_detects_existing_datetime_prefix(self):
        self.assertTrue(message_has_time_head("2026-06-25 09:30 要点"))
        self.assertTrue(message_has_time_head("2026-06-25 09:30:12 要点"))
        self.assertFalse(message_has_time_head("09:30 要点"))
        self.assertFalse(message_has_time_head(""))

    def test_message_matches_filter_content_handles_string_list_and_empty_config(self):
        self.assertTrue(message_matches_filter_content("ABC 正文", "ABC"))
        self.assertFalse(message_matches_filter_content("XYZ 正文", "ABC"))
        self.assertTrue(message_matches_filter_content("XYZ 正文", ["ABC", "XYZ"]))
        self.assertFalse(message_matches_filter_content("", "ABC"))
        self.assertTrue(message_matches_filter_content("", None))

    def test_contains_baidu_pan_content_matches_text_and_raw_links(self):
        self.assertTrue(contains_baidu_pan_content("下载链接 pan.baidu.com/s/abcd"))
        self.assertTrue(contains_baidu_pan_content("", [{"url": "https://pan.baidu.com/s/efgh"}]))
        self.assertFalse(contains_baidu_pan_content("https://example.com/file", [{"url": "https://example.com"}]))

    def test_build_baidu_pan_notify_text_includes_all_available_context(self):
        text = build_baidu_pan_notify_text(
            "group-a",
            "msg-1",
            content="main body",
            raw_links=[{"url": "https://pan.baidu.com/s/abcd"}],
            image_key="img-1",
            ocr_text="pan.baidu.com/s/efgh code1234",
        )

        self.assertIn("pan.baidu.com notify-only", text)
        self.assertIn("group-a", text)
        self.assertIn("msg_id=msg-1", text)
        self.assertIn("image_key=img-1", text)
        self.assertIn("content:\nmain body", text)
        self.assertIn("raw_links:\nhttps://pan.baidu.com/s/abcd", text)
        self.assertIn("ocr_text:\npan.baidu.com/s/efgh code1234", text)

    def test_contains_vip_publish_group_content_matches_marker(self):
        self.assertTrue(contains_vip_publish_group_content("prefix VIP\u4fe1\u606f\u53d1\u5e03\u7fa4 suffix"))
        self.assertFalse(contains_vip_publish_group_content("ordinary content"))

    def test_structured_payload_helpers_match_worker_skip_rules(self):
        self.assertFalse(has_structured_message_payload([], []))
        self.assertTrue(has_structured_message_payload(["img-1"], []))
        self.assertTrue(has_structured_message_payload([], [{"url": "https://example.com"}]))

        self.assertTrue(should_skip_empty_raw_message("", [], []))
        self.assertFalse(should_skip_empty_raw_message("", ["img-1"], []))
        self.assertFalse(should_skip_empty_raw_message("正文", [], []))

        self.assertTrue(should_discard_empty_clean_message("", [], []))
        self.assertFalse(should_discard_empty_clean_message("", [], [{"url": "https://example.com"}]))
        self.assertFalse(should_discard_empty_clean_message("正文", [], []))

    def test_build_failed_ocr_retry_entries_uses_default_text_self_sufficient_rule(self):
        entries, skipped = build_failed_ocr_retry_entries(
            "msg-1",
            ["img-1"],
            {"img-1": None},
            "鎻愬彇鐮?1234 https://example.com",
            "2026-06-19T01:02:03Z",
            True,
        )

        self.assertEqual(entries, [])
        self.assertEqual(skipped, 1)

    def test_build_message_ingest_payload_keeps_publication_and_ingest_times_distinct(self):
        payload, created_at_iso, _image_entries = build_message_ingest_payload(
            "msg-distinct-anchor",
            "body",
            "1719123456789",
            [],
            False,
            {},
            [],
            ingested_at="2024-06-23T06:17:40Z",
        )

        self.assertEqual(created_at_iso, "2024-06-23T06:17:36Z")
        self.assertEqual(payload["createdAt"], "2024-06-23T06:17:36Z")
        self.assertEqual(payload["ingestedAt"], "2024-06-23T06:17:40Z")

    def test_build_failed_ocr_retry_entries_preserves_original_ingest_time(self):
        entries, skipped = build_failed_ocr_retry_entries(
            "om-original-anchor",
            ["img-anchor"],
            {"img-anchor": None},
            "",
            "2026-10-22T05:00:00Z",
            True,
            ingested_at="2026-10-22T05:00:03Z",
        )

        self.assertEqual(skipped, 0)
        self.assertEqual(entries[0]["createdAt"], "2026-10-22T05:00:00Z")
        self.assertEqual(entries[0]["ingestedAt"], "2026-10-22T05:00:03Z")

    def test_build_failed_ocr_retry_entries_does_not_fabricate_ingest_time(self):
        entries, skipped = build_failed_ocr_retry_entries(
            "om-no-anchor",
            ["img-no-anchor"],
            {"img-no-anchor": None},
            "",
            "2026-10-22T05:00:00Z",
            True,
        )

        self.assertEqual(skipped, 0)
        self.assertNotIn("ingestedAt", entries[0])


if __name__ == "__main__":
    unittest.main()
