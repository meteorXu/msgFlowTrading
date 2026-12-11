import json
import unittest

from content_filter import clean_text
from message_parser import (
    append_link,
    extract_text_and_images,
    extract_card_message_time,
    extract_text,
    extract_urls,
    get_message_body_content,
    normalize_extracted_url,
)


class MessageParserTests(unittest.TestCase):
    def test_get_message_body_content_accepts_raw_api_and_cli_shapes(self):
        self.assertEqual(
            get_message_body_content({"body": {"content": '{"text":"ordinary"}'}}),
            '{"text":"ordinary"}',
        )
        self.assertEqual(get_message_body_content({"content": "ordinary"}), "ordinary")

    def test_cli_content_shape_parses_interactive_placeholder_and_image(self):
        content = (
            '{"title":null,"elements":[['
            '{"tag":"img","image_key":"img_v3_example"},'
            '{"tag":"text","text":"请升级至最新版本客户端，以查看内容"}'
            ']]}'
        )
        body = get_message_body_content({"msg_type": "interactive", "content": content})
        text_parts, image_keys, _ = extract_text_and_images(body)
        self.assertEqual(text_parts, ["请升级至最新版本客户端，以查看内容"])
        self.assertEqual(image_keys, ["img_v3_example"])

    def test_cli_plain_text_content_remains_parseable(self):
        self.assertEqual(extract_text_and_images(get_message_body_content({"content": "hello"}))[0], ["hello"])

    def test_rich_text_br_keeps_speaker_header_on_its_own_line(self):
        content = {
            "body": {
                "elements": [
                    {
                        "tag": "markdown",
                        "property": {
                            "elements": [
                                {
                                    "tag": "plain_text",
                                    "property": {"content": "speaker 12-08 19:10:58"},
                                },
                                {"tag": "br"},
                                {
                                    "tag": "plain_text",
                                    "property": {"content": "prose follows"},
                                },
                            ]
                        },
                    }
                ]
            }
        }

        text_parts, _, _ = extract_text_and_images(content)
        expected = "speaker 12-08 19:10:58\nprose follows"
        self.assertEqual("".join(text_parts), expected)
        self.assertEqual(extract_text(content), expected)
        self.assertEqual(clean_text(expected), expected)

    def test_raw_card_content_extracts_schema_2_text_and_attachment_image_origin(self):
        placeholder = "\u8bf7\u5347\u7ea7\u81f3\u6700\u65b0\u7248\u672c\u5ba2\u6237\u7aef\uff0c\u4ee5\u67e5\u770b\u5185\u5bb9"
        card = {
            "schema": "2.0",
            "body": {
                "elements": [
                    {"tag": "markdown", "content": "\u5468\u4e8c\u76d8\u524d\u601d\u8def"},
                    {
                        "tag": "collapsible_panel",
                        "elements": [
                            {"tag": "plain_text", "text": "\u652f\u6491\u4f4d\u4e0e\u98ce\u9669"},
                            {"tag": "img", "image_key": "16"},
                        ],
                    },
                ],
            },
        }
        content = {
            "title": None,
            "json_card": json.dumps(card, ensure_ascii=False),
            "json_attachment": json.dumps(
                {"images": {"16": {"origin_key": "img_v3_actual"}}},
                ensure_ascii=False,
            ),
            "elements": [[{"tag": "text", "text": placeholder}]],
        }

        text_parts, image_keys, _ = extract_text_and_images(json.dumps(content, ensure_ascii=False))

        self.assertEqual(text_parts, ["\u5468\u4e8c\u76d8\u524d\u601d\u8def", "\n", "\u652f\u6491\u4f4d\u4e0e\u98ce\u9669"])
        self.assertEqual(image_keys, ["img_v3_actual"])
        self.assertNotIn(placeholder, text_parts)

    def test_raw_card_content_accepts_decoded_card_and_attachment_objects(self):
        content = {
            "json_card": {
                "body": {"elements": [{"tag": "markdown", "content": "plain card text"}]}
            },
            "json_attachment": {"images": {"img-1": {"origin_key": "img_v3_1"}}},
        }

        text_parts, image_keys, _ = extract_text_and_images(content)

        self.assertEqual(text_parts, ["plain card text"])
        self.assertEqual(image_keys, ["img_v3_1"])

    def test_raw_card_schema_2_property_elements_extract_text_and_attachment(self):
        card = {
            "schema": "2.0",
            "body": {
                "property": {
                    "elements": [
                        {
                            "tag": "markdown",
                            "property": {
                                "elements": [
                                    {
                                        "tag": "plain_text",
                                        "property": {"content": "\u7fa4\u6d88\u606f\u6807\u9898"},
                                    },
                                    {
                                        "tag": "blockquote",
                                        "property": {
                                            "elements": [
                                                {
                                                    "tag": "plain_text",
                                                    "property": {"content": "\u8fd9\u662f\u6b63\u6587\u5185\u5bb9"},
                                                }
                                            ]
                                        },
                                    },
                                ]
                            },
                        }
                    ]
                },
                "tag": "body",
            },
        }
        body_content = json.dumps(
            {
                "json_card": json.dumps(card, ensure_ascii=False),
                "json_attachment": json.dumps(
                    {"images": {"16": {"origin_key": "img_v3_shared"}}},
                    ensure_ascii=False,
                ),
            },
            ensure_ascii=False,
        )

        raw_message = {"body": {"content": body_content}, "msg_type": "interactive"}
        text_parts, image_keys, _ = extract_text_and_images(
            get_message_body_content(raw_message)
        )

        self.assertEqual(
            text_parts,
            ["\u7fa4\u6d88\u606f\u6807\u9898", "\n", "\u8fd9\u662f\u6b63\u6587\u5185\u5bb9"],
        )
        self.assertEqual(image_keys, ["img_v3_shared"])

    def test_interactive_card_converts_br_to_newlines_and_omits_first_time_element(self):
        card = {
            "schema": "2.0",
            "body": {
                "property": {
                    "elements": [
                        {
                            "id": "sent_time",
                            "tag": "markdown",
                            "property": {
                                "elements": [
                                    {
                                        "id": "sent_time_0",
                                        "tag": "plain_text",
                                        "property": {"content": "2026-10-26 13:37:04"},
                                    }
                                ]
                            },
                        },
                        {
                            "id": "message_panel",
                            "tag": "collapsible_panel",
                            "property": {
                                "header": {
                                    "title": {
                                        "tag": "plain_text",
                                        "property": {"content": "消息内容"},
                                    }
                                },
                                "elements": [
                                    {
                                        "id": "message_text",
                                        "tag": "markdown",
                                        "property": {
                                            "elements": [
                                                {"tag": "plain_text", "property": {"content": "格兰投研"}},
                                                {"tag": "br"},
                                                {"tag": "plain_text", "property": {"content": "指数观点"}},
                                                {"tag": "br"},
                                                {"tag": "plain_text", "property": {"content": "关注支撑位"}},
                                            ]
                                        },
                                    }
                                ],
                            },
                        },
                    ]
                }
            },
        }
        content = json.dumps({"json_card": json.dumps(card, ensure_ascii=False)}, ensure_ascii=False)

        self.assertEqual(extract_card_message_time(content), "2026-10-26 13:37:04")
        text_parts, _, _ = extract_text_and_images(content)
        self.assertEqual("".join(text_parts), "格兰投研\n指数观点\n关注支撑位")
        self.assertEqual(extract_text(content), "格兰投研\n指数观点\n关注支撑位")
        self.assertEqual(clean_text("".join(text_parts)), "格兰投研\n指数观点\n关注支撑位")

    def test_invalid_first_card_time_stays_in_message_body(self):
        content = {
            "body": {
                "property": {
                    "elements": [
                        {"tag": "markdown", "property": {"content": "Not a timestamp"}},
                        {"tag": "plain_text", "property": {"content": "Body"}},
                    ]
                }
            }
        }

        self.assertIsNone(extract_card_message_time(content))
        text_parts, _, _ = extract_text_and_images(content)
        self.assertEqual(text_parts, ["Not a timestamp", "\n", "Body"])

    def test_content_v2_falls_back_to_legacy_content_when_empty(self):
        content = {
            "content_v2": [],
            "content": {"elements": [{"tag": "text", "text": "legacy content"}]},
        }

        self.assertEqual(extract_text_and_images(content)[0], ["legacy content"])

    def test_content_v2_takes_precedence_over_legacy_content(self):
        content = {
            "content_v2": {"elements": [{"tag": "text", "text": "new content"}]},
            "content": {"elements": [{"tag": "text", "text": "legacy content"}]},
        }

        self.assertEqual(extract_text_and_images(content)[0], ["new content"])

    def test_card_header_title_is_discarded(self):
        content = {
            "header": {"title": "频道标题，不应进入消息正文"},
            "body": {"elements": [{"tag": "text", "text": "真实正文"}]},
        }

        text_parts, image_keys, _ = extract_text_and_images(content)

        self.assertEqual(text_parts, ["真实正文"])
        self.assertEqual(image_keys, [])

    def test_raw_card_header_title_is_discarded_but_body_is_kept(self):
        card = {
            "schema": "2.0",
            "header": {
                "title": {"tag": "plain_text", "content": "卡片标题，不应进入消息正文"},
            },
            "body": {
                "elements": [{"tag": "markdown", "content": "真实正文"}],
            },
        }
        content = {
            "json_card": json.dumps(card, ensure_ascii=False),
            "json_attachment": "{}",
        }

        text_parts, image_keys, _ = extract_text_and_images(
            json.dumps(content, ensure_ascii=False)
        )

        self.assertEqual(text_parts, ["真实正文"])
        self.assertEqual(image_keys, [])

    def test_nested_card_header_title_is_discarded(self):
        card = {
            "schema": "2.0",
            "body": {
                "property": {
                    "elements": [
                        {"tag": "markdown", "property": {"content": "正文内容"}},
                        {
                            "tag": "collapsible_panel",
                            "property": {
                                "header": {
                                    "title": {
                                        "id": "_2",
                                        "tag": "plain_text",
                                        "property": {"content": "一手订阅微信prp7878"},
                                    },
                                },
                                "elements": [
                                    {"tag": "markdown", "property": {"content": "面板正文"}},
                                ],
                            },
                        },
                    ],
                },
            },
        }
        content = {
            "json_card": json.dumps(card, ensure_ascii=False),
            "json_attachment": "{}",
        }

        text_parts, _, _ = extract_text_and_images(
            json.dumps(content, ensure_ascii=False)
        )

        self.assertEqual(text_parts, ["正文内容", "\n", "面板正文"])

    def test_normalize_extracted_url_strips_attachment_suffix(self):
        raw = "https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf,fileName=sample.pdf"
        self.assertEqual(
            normalize_extracted_url(raw),
            "https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf",
        )

    def test_extract_urls_uses_normalized_attachment_url(self):
        text = (
            "附件下载 "
            "https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf,fileName=sample.pdf"
        )
        self.assertEqual(
            extract_urls(text),
            ["https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf"],
        )

    def test_append_link_dedupes_on_normalized_url(self):
        links = []
        seen = set()
        append_link(
            "https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf,fileName=sample.pdf",
            links,
            seen,
            source="raw_text",
        )
        append_link(
            "https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf",
            links,
            seen,
            source="raw_text",
        )
        self.assertEqual(len(links), 1)
        self.assertEqual(
            links[0]["url"],
            "https://pushmedia.oss-cn-beijing.aliyuncs.com/zsxq/20260718/sample.pdf",
        )


    def _schema2_card(self, inner_elements, attachment=None, sent_time="2026-12-10 21:08:37"):
        card = {
            "schema": "2.0",
            "body": {
                "property": {
                    "elements": [
                        {
                            "tag": "markdown",
                            "property": {
                                "elements": [
                                    {"tag": "plain_text", "property": {"content": sent_time}}
                                ]
                            },
                        },
                        {
                            "tag": "collapsible_panel",
                            "property": {
                                "header": {"title": {"tag": "plain_text", "property": {"content": "1一手订阅"}}},
                                "elements": [
                                    {"tag": "markdown", "property": {"elements": inner_elements}}
                                ],
                            },
                        },
                    ]
                },
                "tag": "body",
            },
        }
        obj = {"json_card": json.dumps(card, ensure_ascii=False), "card_schema": 2}
        if attachment is not None:
            obj["json_attachment"] = attachment
        return json.dumps(obj, ensure_ascii=False)

    def test_inline_link_node_mid_line_is_kept_and_ingested(self):
        # Mirrors the 2026-12-10 21:08 咕咕侠 card: "...板-周五：" + link + "策略已更"
        url = "https://share.note.youdao.com/s/XW6HBpLU"
        content = self._schema2_card([
            {"tag": "plain_text", "property": {"content": "咕咕侠  12-10 21:08:36"}},
            {"tag": "br"},
            {"tag": "plain_text", "property": {"content": "板-周五："}},
            {"tag": "link", "property": {"content": url, "url": {"url": url}}},
            {"tag": "plain_text", "property": {"content": "   策略已更"}},
        ])
        text_parts, _, links = extract_text_and_images(content)
        self.assertEqual(
            "".join(text_parts),
            "咕咕侠  12-10 21:08:36\n板-周五：" + url + "   策略已更",
        )
        self.assertEqual([entry["url"] for entry in links], [url])

    def test_speaker_heading_runs_join_but_plain_text_blocks_break_lines(self):
        # Mirrors the 2026-12-10 19:41 and 19:44 cards: inline heading runs
        # glued the speaker timestamp to the body before the next speaker.
        cases = [
            (
                ["嘴哥3906  12-10 18", ":54", ":53", "刚进群几天，还得找找节奏"],
                "凤雏  12-10 19:41:09",
                "节奏挺好的",
            ),
            (
                ["嫑孬  12-10 19:42", ":29", "扯，我是个菜鸡"],
                "凤雏  12-10 19:44:18",
                "自信一点",
            ),
        ]
        for heading_runs, next_speaker, next_body in cases:
            with self.subTest(next_speaker=next_speaker):
                content = self._schema2_card([
                    {
                        "tag": "heading",
                        "property": {
                            "elements": [
                                {"tag": "plain_text", "property": {"content": value}}
                                for value in heading_runs
                            ]
                        },
                    },
                    {"tag": "plain_text", "property": {"content": next_speaker}},
                    {"tag": "br"},
                    {"tag": "plain_text", "property": {"content": next_body}},
                ])
                text_parts, _, _ = extract_text_and_images(content)
                self.assertEqual(
                    "".join(text_parts),
                    f"{''.join(heading_runs[:-1])}\n"
                    f"{heading_runs[-1]}\n"
                    f"{next_speaker}\n"
                    f"{next_body}",
                )

    def test_timestamp_inside_plain_text_body_is_not_split(self):
        content = self._schema2_card([
            {"tag": "plain_text", "property": {"content": "盘后记录"}},
            {"tag": "br"},
            {"tag": "plain_text", "property": {"content": "会议 2026-12-10 19:41:09 继续讨论"}},
        ])
        text_parts, _, _ = extract_text_and_images(content)
        self.assertEqual(
            "".join(text_parts),
            "盘后记录\n会议 2026-12-10 19:41:09 继续讨论",
        )

    def test_file_link_node_renders_label_and_url_and_is_ingested(self):
        # Mirrors the 2026-12-10 21:10 复盘哥 card: a PDF attachment link after two <br>.
        url = "https://pushmedia.oss-cn-beijing.aliyuncs.com/chat/2026/12/819a86e72e0549a1ad6960fc97383fcc.pdf"
        content = self._schema2_card([
            {"tag": "plain_text", "property": {"content": "复盘哥交易决策室 2026-12-10 21:10:42"}},
            {"tag": "br"},
            {"tag": "br"},
            {
                "tag": "link",
                "property": {"content": "2026.12.10深度复盘.pdf,fileSize=7845023", "url": {"url": url}},
            },
        ])
        text_parts, _, links = extract_text_and_images(content)
        self.assertEqual(
            "".join(text_parts),
            "复盘哥交易决策室 2026-12-10 21:10:42\n\n2026.12.10深度复盘.pdf " + url,
        )
        self.assertEqual([entry["url"] for entry in links], [url])

    def test_link_url_under_property_is_extracted_even_without_top_level_url(self):
        card = {
            "body": {
                "elements": [
                    {
                        "tag": "markdown",
                        "property": {
                            "elements": [
                                {"tag": "plain_text", "property": {"content": "参见"}},
                                {
                                    "tag": "link",
                                    "property": {
                                        "content": "研报",
                                        "url": {"url": "https://example.com/report.pdf"},
                                    },
                                },
                            ]
                        },
                    }
                ]
            }
        }
        text_parts, _, links = extract_text_and_images(card)
        self.assertEqual("".join(text_parts), "参见研报 https://example.com/report.pdf")
        self.assertEqual([entry["url"] for entry in links], ["https://example.com/report.pdf"])

if __name__ == "__main__":
    unittest.main()
