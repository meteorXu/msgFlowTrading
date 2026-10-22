import unittest

from message_parser import (
    append_link,
    extract_text_and_images,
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


if __name__ == "__main__":
    unittest.main()
