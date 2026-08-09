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

    def test_vertical_stock_table_with_partial_header_is_rebuilt_as_rows(self):
        raw = "\n".join([
            "李朋 2026-07-15 20:09:59",
            "食品",
            "代码",
            "605089",
            "味知香",
            "10.03%",
            "20.19",
            "5114万",
            "000596",
            "古井贡酒",
            "10.00%",
            "88.53",
            "6.30亿",
            "600199",
            "金种子酒",
            "9.98%",
            "6.94",
            "2.21亿",
        ])

        self.assertEqual(
            _clean_ocr_text(raw),
            "\n".join([
                "李朋 2026-07-15 20:09:59",
                "食品",
                "代码 名称 涨幅 现价 总金额",
                "605089 味知香 10.03% 20.19 5114万",
                "000596 古井贡酒 10.00% 88.53 6.30亿",
                "600199 金种子酒 9.98% 6.94 2.21亿",
            ]),
        )

    def test_vertical_rank_table_is_rebuilt_as_rows(self):
        raw = "\n".join([
            "药。下图，单位是万。",
            "前五名",
            "半导体",
            "13",
            "307903",
            "-6.13%",
            "通信",
            "7",
            "28672",
            "-2.48%",
            "机器人",
            "8",
            "21541",
            "-0.40%",
            "后五名",
            "消费",
            "9",
            "-10172",
            "2.74%",
            "券商",
            "5",
            "-22133",
            "2.54%",
        ])

        self.assertEqual(
            _clean_ocr_text(raw),
            "\n".join([
                "药。下图，单位是万。",
                "前五名",
                "半导体 13 307903 -6.13%",
                "通信 7 28672 -2.48%",
                "机器人 8 21541 -0.40%",
                "后五名",
                "消费 9 -10172 2.74%",
                "券商 5 -22133 2.54%",
            ]),
        )


    def test_vertical_compare_table_is_rebuilt_as_rows(self):
        raw = "\n".join([
            "Table 2: TSMC 3Q26 Guidance vs JPMe / Cons / Survey",
            "Rev QoQ 12%",
            "GM 66% 67",
            "OPM 57% 59",
            "PMe",
            "12%",
            "67.6%",
            "59.3%",
            "Cons",
            "66.5%",
            "58.1%",
            "Survey",
            "12.2%",
            "68.4%",
            "idance vs JPMe / Cons / Survey",
            "37%",
            "58bn",
            "36%",
            "55bn",
            "57.8bn",
            "$57.8bn",
            "$55bn",
        ])

        self.assertEqual(
            _clean_ocr_text(raw),
            "\n".join([
                "Table 2: TSMC 3Q26 Guidance vs JPMe / Cons / Survey",
                "Rev QoQ 12%",
                "GM 66% 67",
                "OPM 57% 59",
                "PMe 12% 67.6% 59.3%",
                "Cons 66.5% 58.1%",
                "Survey 12.2% 68.4%",
                "idance vs JPMe / Cons / Survey",
                "37%",
                "58bn",
                "36%",
                "55bn",
                "57.8bn",
                "$57.8bn",
                "$55bn",
            ]),
        )


if __name__ == "__main__":
    unittest.main()
