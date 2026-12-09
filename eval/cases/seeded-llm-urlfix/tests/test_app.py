from app import clean


def test_spaces_are_quoted():
    assert clean("http://example.com/a b") == "http://example.com/a%20b"


def test_plain_url_unchanged():
    assert clean("http://example.com/x?y=1") == "http://example.com/x?y=1"
