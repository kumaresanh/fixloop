import time

import jwt

SECRET = "change-me"


def issue(user_id, ttl=3600):
    payload = {"sub": user_id, "exp": int(time.time()) + ttl}
    return jwt.encode(payload, SECRET, algorithm="HS256").decode("utf-8")


def read(token):
    """Return the user id, or None if the token is invalid or expired."""
    try:
        return jwt.decode(token, SECRET)["sub"]
    except jwt.InvalidTokenError:
        return None
