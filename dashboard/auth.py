import hashlib
import os
import time
import uuid

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import HTTPException, Request

from common import db
from common.redis import client as redis_client

AUDIENCE = "dashboard"
COOKIE = "dashboard_session"
SESSION_SECONDS = 8 * 3600
MIN_SECRET_LENGTH = 32

# Failed logins are counted in fixed windows that start at the first failure.
LOGIN_WINDOW_SECONDS = 15 * 60
MAX_FAILURES_PER_IP = 10
MAX_FAILURES_PER_EMAIL = 5

hasher = PasswordHasher()
# Verified against when the email is unknown, so a miss takes as long as a wrong password.
_DUMMY_HASH = hasher.hash("not-a-real-password")


def secret() -> str:
    value = os.environ.get("DASHBOARD_JWT_SECRET", "")
    if len(value) < MIN_SECRET_LENGTH:
        raise RuntimeError(f"DASHBOARD_JWT_SECRET must be set to at least {MIN_SECRET_LENGTH} characters")
    return value


def cookie_secure() -> bool:
    return os.environ.get("DASHBOARD_COOKIE_SECURE") == "1"


def client_ip(request: Request) -> str:
    # Behind a reverse proxy every request comes from the proxy's address. With
    # DASHBOARD_TRUST_PROXY=1 use the last X-Forwarded-For entry, which is the one the
    # proxy itself appended. Earlier entries can be forged by the client.
    if os.environ.get("DASHBOARD_TRUST_PROXY") == "1":
        last = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


def _throttle_keys(ip: str, email: str) -> tuple[tuple[str, int], tuple[str, int]]:
    digest = hashlib.sha256(email.encode()).hexdigest()[:32]
    return (
        (f"dashboard:login:ip:{ip}", MAX_FAILURES_PER_IP),
        (f"dashboard:login:email:{digest}", MAX_FAILURES_PER_EMAIL),
    )


async def login_retry_after(ip: str, email: str) -> int:
    """Seconds the caller must wait before trying again, or 0 if a login may proceed."""
    redis = redis_client()
    wait = 0
    for key, limit in _throttle_keys(ip, email):
        count = await redis.get(key)
        if count is not None and int(count) >= limit:
            wait = max(wait, await redis.ttl(key), 1)
    return wait


async def record_login_failure(ip: str, email: str) -> None:
    redis = redis_client()
    for key, _ in _throttle_keys(ip, email):
        await redis.incr(key)
        # Checked on every failure rather than only the first, so a key can never outlive its window.
        if await redis.ttl(key) < 0:
            await redis.expire(key, LOGIN_WINDOW_SECONDS)


async def clear_email_failures(ip: str, email: str) -> None:
    (_, _), (email_key, _) = _throttle_keys(ip, email)
    await redis_client().delete(email_key)


def issue(user_id: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": user_id, "aud": AUDIENCE, "iat": now, "exp": now + SESSION_SECONDS},
        secret(),
        algorithm="HS256",
    )


async def authenticate(email: str, password: str) -> str | None:
    """Returns a signed token when the credentials match a dashboard_users row."""
    async with db.pool().acquire() as conn:
        user = await conn.fetchrow(
            "SELECT id, password_hash FROM dashboard_users WHERE email = $1",
            email.strip().lower(),
        )
    stored = user["password_hash"] if user is not None else _DUMMY_HASH
    try:
        hasher.verify(stored, password)
    except (VerifyMismatchError, InvalidHashError):
        return None
    if user is None:
        return None
    return issue(str(user["id"]))


def _token_from(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.cookies.get(COOKIE)


async def session_user(request: Request) -> str | None:
    """Returns the dashboard user id for a valid token whose row still exists, else None."""
    token = _token_from(request)
    if not token:
        return None
    try:
        claims = jwt.decode(token, secret(), algorithms=["HS256"], audience=AUDIENCE)
        user_id = uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
    async with db.pool().acquire() as conn:
        found = await conn.fetchval("SELECT 1 FROM dashboard_users WHERE id = $1", user_id)
    return str(user_id) if found else None


async def current_user(request: Request) -> str:
    user_id = await session_user(request)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Sign in required.")
    return user_id
