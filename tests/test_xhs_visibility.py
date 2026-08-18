from migrate.browser.xhs_visibility import note_manager_url, visibility_label
from migrate.cli import _parse_visibility_mode


def test_visibility_label():
    assert visibility_label("private") == "仅自己可见"
    assert visibility_label("public") == "公开"


def test_note_manager_url():
    assert (
        note_manager_url("https://creator.xiaohongshu.com", "/new/note-manager")
        == "https://creator.xiaohongshu.com/new/note-manager"
    )


def test_parse_visibility_mode():
    assert _parse_visibility_mode("private") == "private"
    assert _parse_visibility_mode("仅自己可见") == "private"
    assert _parse_visibility_mode("public") == "public"
    assert _parse_visibility_mode("公开") == "public"
