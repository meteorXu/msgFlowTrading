import unittest

from ocr_engine import _utf8_text


class FakeResponse:
    """最小可用的 requests.Response 替身。"""

    def __init__(self, content: bytes, encoding=None, content_type="text/plain"):
        self.content = content
        self.encoding = encoding
        self.content_type = content_type

    @property
    def text(self) -> str:
        # requests 的规则：encoding 为 None 时按 ISO-8859-1 解码 text/*
        encoding = self.encoding or "ISO-8859-1"
        return self.content.decode(encoding, errors="replace")


class Utf8TextTests(unittest.TestCase):
    def test_utf8_chinese_survives_a_text_plain_response(self):
        body = '{"page":1,"text":"易点天下 宝通科技"}'.encode("utf-8")
        response = FakeResponse(body)

        # requests 对没有 charset 的 text/* 会用 ISO-8859-1 —— 就是乱码的来源
        self.assertNotEqual(response.text, '{"page":1,"text":"易点天下 宝通科技"}')

        self.assertEqual(
            _utf8_text(response),
            '{"page":1,"text":"易点天下 宝通科技"}',
        )

    def test_an_explicit_charset_is_respected(self):
        body = '{"text":"易点天下"}'.encode("utf-8")
        response = FakeResponse(body, encoding="utf-8")
        self.assertEqual(_utf8_text(response), '{"text":"易点天下"}')

    def test_latin1_declared_responses_are_upgraded_to_utf8(self):
        # 有些服务端会声明 ISO-8859-1，但内容其实是 UTF-8
        body = '{"text":"宝通科技"}'.encode("utf-8")
        response = FakeResponse(body, encoding="ISO-8859-1")
        self.assertEqual(_utf8_text(response), '{"text":"宝通科技"}')

    def test_a_genuinely_latin1_body_still_decodes(self):
        body = b'{"text":"plain ascii"}'
        response = FakeResponse(body, encoding="ISO-8859-1")
        self.assertEqual(_utf8_text(response), '{"text":"plain ascii"}')


if __name__ == "__main__":
    unittest.main()
