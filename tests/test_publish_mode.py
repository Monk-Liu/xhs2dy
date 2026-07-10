from migrate.browser.dy_publish import _visibility_label


def test_visibility_label():
    assert _visibility_label("private") == "仅自己可见"
    assert _visibility_label("public") == "公开"
