from content_filter import clean_text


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
