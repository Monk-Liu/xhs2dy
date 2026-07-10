from migrate.selectors_loader import get_list, get_selector, load_selectors


def test_load_douyin_selectors():
    data = load_selectors("douyin")
    assert data.get("platform") == "douyin"
    assert get_selector("douyin", "urls", "upload_hub") == "/creator-micro/content/upload"
    assert get_selector("douyin", "publish", "publish_button") == "发布"


def test_load_xhs_selectors():
    data = load_selectors("xhs")
    assert data.get("platform") == "xiaohongshu"
    apis = get_list("xhs", "api", "note_feed")
    assert "/api/sns/web/v1/feed" in apis
