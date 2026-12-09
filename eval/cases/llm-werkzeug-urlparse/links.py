from werkzeug.urls import url_parse

ALLOWED = {"example.com", "docs.example.com"}


def is_safe_redirect(target):
    """Only allow relative paths or our own hosts (open-redirect guard)."""
    url = url_parse(target)
    if not url.scheme and not url.netloc:
        return True
    return url.scheme in ("http", "https") and url.host in ALLOWED
