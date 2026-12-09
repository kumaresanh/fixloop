from app import app


def test_redirect_quotes_target():
    c = app.test_client()
    r = c.get("/go?to=a b/c")
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/search/a%20b/c")


def test_search():
    assert app.test_client().get("/search/x").data == b"results for x"
