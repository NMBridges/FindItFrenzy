import hashlib
import hmac
import os
import time


def secret() -> str:
    return os.environ.get("MEDIA_HMAC_SECRET", "dev-media-secret")


def sign(game_id: str, user_id: str, exp: int) -> str:
    message = f"{game_id}.{user_id}.{exp}".encode()
    return hmac.new(secret().encode(), message, hashlib.sha256).hexdigest()


def headers(game_id: str, user_id: str, ttl: int = 30) -> dict:
    exp = int(time.time()) + ttl
    return {
        "X-Game-Id": game_id,
        "X-User-Id": user_id,
        "X-Exp": str(exp),
        "X-Signature": sign(game_id, user_id, exp),
    }


def verify(game_id: str, user_id: str, exp: str, signature: str) -> bool:
    try:
        expires = int(exp)
    except (TypeError, ValueError):
        return False
    if expires < int(time.time()) or not signature:
        return False
    expected = sign(game_id, user_id, expires)
    return hmac.compare_digest(expected, signature)
