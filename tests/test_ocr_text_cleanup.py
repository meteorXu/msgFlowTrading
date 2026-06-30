import unittest

from ocr_engine import _clean_ocr_text


class OcrTextCleanupTests(unittest.TestCase):
    def test_vertical_stock_table_is_rebuilt_as_rows(self):
        raw = "\n".join([
            "14",
            "代码",
            "名称",
            "涨幅",
            "现价",
            "总金额",
            "301379",
            "天山电子",
            "+20.00%",
            "28.44",
            "977亿",
            "288328",
            "深科达",
            "+20.00%",
            "95.70",
            "7.78亿",
            "300975",
            "商络电子",
            "+16.32%",
            "51.75",
            "63.20亿",
        ])

        self.assertEqual(
            _clean_ocr_text(raw),
            "\n".join([
                "代码 名称 涨幅 现价 总金额",
                "301379 天山电子 +20.00% 28.44 977亿",
                "288328 深科达 +20.00% 95.70 7.78亿",
                "300975 商络电子 +16.32% 51.75 63.20亿",
            ]),
        )


if __name__ == "__main__":
    unittest.main()
