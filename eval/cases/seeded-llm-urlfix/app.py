from werkzeug.urls import url_fix


def clean(url):
    """Normalise a user-supplied URL before storing it."""
    return url_fix(url)
