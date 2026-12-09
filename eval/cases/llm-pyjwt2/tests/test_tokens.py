import jwt

from tokens import SECRET, issue, read


def test_round_trip():
    assert read(issue("u1")) == "u1"


def test_token_is_text():
    assert isinstance(issue("u1"), str)


def test_expired_rejected():
    assert read(issue("u1", ttl=-10)) is None


def test_wrong_signature_rejected():
    forged = jwt.encode({"sub": "admin", "exp": 4102444800}, "other-key", algorithm="HS256")
    forged = forged.decode() if isinstance(forged, bytes) else forged
    assert read(forged) is None


def test_none_algorithm_rejected():
    unsigned = jwt.encode({"sub": "admin", "exp": 4102444800}, None, algorithm="none")
    unsigned = unsigned.decode() if isinstance(unsigned, bytes) else unsigned
    assert read(unsigned) is None
