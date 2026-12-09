from links import is_safe_redirect


def test_relative_ok():
    assert is_safe_redirect("/account")


def test_own_host_ok():
    assert is_safe_redirect("https://docs.example.com/a")


def test_port_does_not_confuse_host():
    assert is_safe_redirect("https://example.com:8443/a")


def test_foreign_host_blocked():
    assert not is_safe_redirect("https://evil.com/a")


def test_userinfo_trick_blocked():
    assert not is_safe_redirect("https://example.com@evil.com/")


def test_javascript_blocked():
    assert not is_safe_redirect("javascript:alert(1)")
