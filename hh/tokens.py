import hashlib
import os
import time
import uuid

import jwt

ACCESS_SECONDS = 15 * 60
ACCOUNT_REFRESH_SECONDS = 7 * 24 * 3600
GUEST_REFRESH_SECONDS = 12 * 3600


def secret() -> str:
    return os.environ.get("JWT_SECRET", "dev-jwt-secret-must-be-32-bytes!!")


def access_token(user_id: str, kind: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": user_id, "kind": kind, "iat": now, "exp": now + ACCESS_SECONDS},
        secret(),
        algorithm="HS256",
    )


def decode_access(token: str) -> dict:
    return jwt.decode(token, secret(), algorithms=["HS256"])


def new_refresh() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


def hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def refresh_ttl(kind: str) -> int:
    return ACCOUNT_REFRESH_SECONDS if kind == "account" else GUEST_REFRESH_SECONDS
