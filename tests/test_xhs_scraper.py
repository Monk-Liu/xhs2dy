from migrate.browser.xhs_scraper import _merge_note_summaries, _parse_state_note


def test_merge_note_summaries_prefers_api_fields():
    api = [
        {
            "note_id": "abc",
            "title": "API Title",
            "desc": "from api",
            "type": "video",
            "xsec_token": "token1",
            "image_list": [{"url_default": "http://a"}],
            "video": {"url": "http://v"},
            "cover": {},
            "published_at": None,
        }
    ]
    state = [
        {
            "note_id": "abc",
            "title": "",
            "desc": "",
            "type": "video",
            "xsec_token": "",
            "image_list": [],
            "video": None,
            "cover": {"url_default": "http://cover"},
            "published_at": None,
        },
        {
            "note_id": "xyz",
            "title": "Only in state",
            "desc": "",
            "type": "normal",
            "xsec_token": "t2",
            "image_list": [],
            "video": None,
            "cover": {},
            "published_at": None,
        },
    ]
    merged = _merge_note_summaries(api, state)
    by_id = {n["note_id"]: n for n in merged}
    assert len(merged) == 2
    assert by_id["abc"]["title"] == "API Title"
    assert by_id["abc"]["video"]["url"] == "http://v"
    assert by_id["xyz"]["title"] == "Only in state"


def test_parse_state_note():
    item = {
        "noteId": "0123456789abcdef01234567",
        "displayTitle": "Hello",
        "type": "video",
        "xsecToken": "tok",
        "cover": {"urlDefault": "http://c"},
    }
    summary = _parse_state_note(item)
    assert summary is not None
    assert summary["note_id"] == "0123456789abcdef01234567"
    assert summary["title"] == "Hello"
    assert summary["type"] == "video"
    assert summary["xsec_token"] == "tok"
