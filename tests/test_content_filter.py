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
