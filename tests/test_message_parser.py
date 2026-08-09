import unittest

from message_parser import append_link, extract_urls, normalize_extracted_url


class MessageParserTests(unittest.TestCase):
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
