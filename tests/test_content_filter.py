from content_filter import clean_text, contains_any_keyword, sanitize_html_text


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
    assert clean_text("26.07.01 \u52a0\u5927\u690d\u7269\u5fae\u4fe1 \u5927\u91d1\u878d") == "26.07.01  \u5927\u91d1\u878d"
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
    ) == "正文 & 说明\nhttps://example.com/a打开"
