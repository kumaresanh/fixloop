from app import app


def test_decimal_is_exact_string():
    r = app.test_client().get("/price")
    assert r.get_json() == {"amount": "19.99", "currency": "EUR"}
