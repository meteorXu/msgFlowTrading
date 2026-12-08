import unittest

from content_filter import clean_text, contains_any_keyword, sanitize_html_text


def load_tests(loader, tests, pattern):
    """让 unittest 也能跑这个文件里的 pytest 风格用例。

    CI 跑的是 ``python -m unittest discover``，它只认 TestCase ——
    这个文件之前全是模块级函数，等于**一次都没被执行过**。
    """
    suite = unittest.TestSuite()
    for name, obj in list(globals().items()):
        if name.startswith("test_") and callable(obj):
            suite.addTest(unittest.FunctionTestCase(obj))
    return suite


def test_clean_text_always_removes_subscription_and_card_title_noise():
    assert clean_text("\u4e00\u624b\u8ba2\u9605\n\u6d88\u606f\u5185\u5bb9\nreal body") == "real body"


def test_contains_any_keyword_supports_literals_regexes_and_string_config():
    assert contains_any_keyword("废话 @修仙之路 心魔渊", ["@修仙之路"])
    assert contains_any_keyword("下载第 42 集", [r"regex:\d+"])
    assert contains_any_keyword("ABC 正文", "ABC")
    assert not contains_any_keyword("正常观点", ["@修仙之路"])


def test_clean_text_treats_string_keyword_as_one_keyword():
    assert clean_text("ABC 正文", kws="ABC") == "正文"


def test_clean_text_removes_subscription_and_message_labels():
    assert clean_text("一手订阅\n消息内容\n真实正文", kws=["一手订阅", "消息内容"]) == "真实正文"


def test_clean_text_removes_full_plant_wechat_promo():
    assert clean_text(
        "\u4eca\u65e5\u89c2\u70b9 \u52a0\u5c0f\u690d\u7269\u5fae\u4fe1\uff1aprp7878",
        kws=["prp7878", "\u52a0\u5c0f\u690d\u7269\u5fae\u4fe1\uff1a"],
    ) == "\u4eca\u65e5\u89c2\u70b9"


def test_clean_text_removes_plant_vx_promo_before_keyword_fragments():
    assert clean_text(
        "\u9632\u65ad\u66f4+\u5c0f\u690d\u7269VX\uff1aprp7878",
        kws=["prp7878", "\u9632\u65ad\u66f4\\+\u5c0f\u690d\u7269VX\uff1aprp7878"],
    ) == ""


def test_clean_text_removes_misread_plant_wechat_promo():
    assert clean_text("大小植物微信：\n大家好") == "大家好"


def test_clean_text_preserves_short_text_around_plant_promo():
    assert clean_text("\u8e0f\u7a7a\u690d\u7269\u5fae\u4fe1\uff1aprp7878") == "\u8e0f\u7a7a"
    assert clean_text(
        "\u5c3e\u76d8\u6253\u7801\uff1f\u690d\u7269\u5fae\u4fe1\uff1aprp7878\u548c\u7206\u4ed3\u6709\u5565\u533a\u522b..."
    ) == "\u5c3e\u76d8\u6253\u7801\uff1f\u548c\u7206\u4ed3\u6709\u5565\u533a\u522b..."


def test_clean_text_removes_large_plant_promo_variants():
    # 清洗完之后连续空格会被压成一个(clean_text 里的空白归一化)，所以这里期望的是一个空格 —— 这条断言以前从来没被执行过，是旧的。
    assert clean_text("26.07.01 加大植物微信 大金融") == "26.07.01 大金融"
    assert clean_text("26.07.01 \u690d\u7269\u5fae\u5fae\u673a\u5668\u4eba") == "26.07.01 \u673a\u5668\u4eba"



def test_clean_text_removes_syr_png_noise_path():
    assert clean_text(r"alpha C:\Users\Administrator\Desktop\syr.png omega") == "alpha  omega"
    assert clean_text(r"alpha C:/Users/Administrator/Desktop/syr.png omega") == "alpha  omega"


def test_clean_text_removes_truncated_plant_promo_fragments():
    assert clean_text("1D: 100079\n\u52a0\u5c0f\u690d\u7269\u5fae\n\u7b2c\u4e8c\u6761\u817f") == "\u7b2c\u4e8c\u6761\u817f"
    assert clean_text("\u52a0\u5fae") == ""
    assert clean_text("\u690d\u7269\u5fae") == ""


def test_sanitize_html_text_removes_markup_and_keeps_readable_text():
    assert sanitize_html_text(
        '<div style="text-align:center"><span class="authorname ">作者</span><br><strong>标题</strong></div>'
    ) == "作者\n标题"


def test_sanitize_html_text_drops_non_content_nodes_and_keeps_anchor_url():
    assert sanitize_html_text(
        '<style>.authorname{font-size:12px}</style><p>正文&nbsp;&amp;&nbsp;说明</p>'
        '<a href="https://example.com/a">打开</a><img src="imgs/a.jpg">'
    # 锚点会变成 " href "，所以 URL 后面带一个空格；
    # &nbsp; 解出来是不可断行空格，不是普通空格 —— 这条断言也是旧的
    # （这个文件以前是 pytest 风格，CI 用 unittest 跑，等于一次都没执行过）。
    ) == "正文 & 说明\nhttps://example.com/a 打开"


def test_clean_text_never_touches_a_url():
    """清洗规则不许碰链接。

    全局关键词里有 "/n"、电话号码正则是 1[3-9] 开头的 11 位 ——
    两者都会命中 URL **内部**，把链接改掉样甚至拆散。
    """
    assert clean_text("看看 https://x.com/news 这个链接") == "看看 https://x.com/news 这个链接"
    # 11 位数字在 URL 里面也不能被当电话打码
    assert (
        clean_text("https://a.com/13800138000/x")
        == "https://a.com/13800138000/x"
    )
    # 查询串里的 & 和 ? 也得原样留着
    assert clean_text("https://x.com/news?a=1&b=2 保留") == "https://x.com/news?a=1&b=2 保留"
    # 链接里带推广关键词
    assert clean_text("https://x.com/prp123 走") == "https://x.com/prp123 走"


def test_clean_text_preserves_legacy_blacklist_domains():
    text = (
        "\u770b\u4e0b\u9762\n"
        "https://pan.baidu.com/s/abc?pwd=1234\n"
        "https://weibo.com/1234567890/xyz\n"
        "https://www.bilibili.com/video/BV1xx\n"
        "https://v.douyin.com/abc/\n"
        "https://tieba.baidu.com/p/123"
    )
    assert clean_text(text, kws={"url_patterns": [
        "pan.baidu.com",
        "tieba.baidu.com",
        "weibo.com",
        "bilibili.com",
        "douyin.com",
    ]}) == text


def test_clean_text_removes_default_labels_without_hiding_links():
    text = "\u4e00\u624b\u8ba2\u9605\n\u6d88\u606f\u5185\u5bb9\nhttps://pan.baidu.com/s/abc?pwd=1234"
    assert clean_text(text) == "https://pan.baidu.com/s/abc?pwd=1234"


def test_clean_text_still_masks_standalone_phone_numbers():
    assert clean_text("\u7535\u8bdd 13800138000") == "\u7535\u8bdd ****_mask****"


def test_clean_text_preserves_semantic_blank_line_between_blocks():
    text = "speaker 12-08 19:10:58\nprose text\n\nnext speaker\nnext prose"
    assert clean_text(text) == text


def test_collect_ingest_links_scans_the_raw_text_too():
    """链接清单不能只看清洗后的正文 —— 清洗动过的链接等于丢了。"""
    from worker_message_pipeline import collect_ingest_links

    raw = "看 https://x.com/news 这个"
    cleaned = "看 ****_mask**** 这个"  # 假设清洗把链接改坏了
    links, count = collect_ingest_links([], cleaned, raw)
    urls = [entry["url"] for entry in links]
    assert "https://x.com/news" in urls
    assert count >= 1
