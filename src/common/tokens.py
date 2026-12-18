"""Access tokens for players and service tokens between the global layer and cells.

Access tokens are ES256 when JWT_PRIVATE_KEY (account service) or JWT_PUBLIC_KEY (everything that
only checks them) is set, so a cell can verify players with the public key and can never mint a
token. With neither set, development falls back to HS256 with JWT_SECRET.

Service tokens are short HS256 tokens signed with SERVICE_SECRET and addressed to one audience,
"global" or a cell id, for the few calls that cross between the global layer and a cell.

    python -m common.tokens keygen    prints a new ES256 key pair as environment values
"""

import hashlib
import os
import sys
import time
import uuid

import jwt

ACCESS_SECONDS = 15 * 60
ACCOUNT_REFRESH_SECONDS = 7 * 24 * 3600
GUEST_REFRESH_SECONDS = 12 * 3600
SERVICE_SECONDS = 60
# A cell and the global layer can disagree by a few seconds. PyJWT rejects an iat even slightly
# in the future, which would 401 every call from the clock that is ahead.
SKEW_SECONDS = 10
GLOBAL = "global"


def secret() -> str:
    return os.environ.get("JWT_SECRET", "dev-jwt-secret-must-be-32-bytes!!")


def _pem(name: str) -> str:
    # Hosts that keep variables on one line can store the PEM with literal \n.
    return os.environ.get(name, "").strip().replace("\\n", "\n")


def _private_key():
    raw = _pem("JWT_PRIVATE_KEY")
    if not raw:
        return None
    from cryptography.hazmat.primitives import serialization

    return serialization.load_pem_private_key(raw.encode(), password=None)


def _public_key():
    raw = _pem("JWT_PUBLIC_KEY")
    if raw:
        from cryptography.hazmat.primitives import serialization

        return serialization.load_pem_public_key(raw.encode())
    private = _private_key()
    return private.public_key() if private is not None else None


def access_token(user_id: str, kind: str, name: str = "") -> str:
    now = int(time.time())
    # The name rides along so a lobby can show it without asking the account service.
    claims = {"sub": user_id, "kind": kind, "name": name, "iat": now, "exp": now + ACCESS_SECONDS}
    private = _private_key()
    if private is not None:
        return jwt.encode(claims, private, algorithm="ES256")
    if _pem("JWT_PUBLIC_KEY"):
        raise RuntimeError("JWT_PUBLIC_KEY is set without JWT_PRIVATE_KEY, so this process cannot issue tokens")
    return jwt.encode(claims, secret(), algorithm="HS256")


def decode_access(token: str) -> dict:
    public = _public_key()
    if public is not None:
        return jwt.decode(token, public, algorithms=["ES256"], leeway=SKEW_SECONDS)
    return jwt.decode(token, secret(), algorithms=["HS256"], leeway=SKEW_SECONDS)


def service_secret() -> str:
    return os.environ.get("SERVICE_SECRET", "dev-service-secret-must-be-32-bytes")


def service_token(audience: str, issuer: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"iss": issuer, "aud": audience, "iat": now, "exp": now + SERVICE_SECONDS},
        service_secret(),
        algorithm="HS256",
    )


def verify_service(token: str, audience: str) -> dict:
    return jwt.decode(token, service_secret(), algorithms=["HS256"], audience=audience, leeway=SKEW_SECONDS)


def new_refresh() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


def hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def refresh_ttl(kind: str) -> int:
    return ACCOUNT_REFRESH_SECONDS if kind == "account" else GUEST_REFRESH_SECONDS


def _keygen() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    private_pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    print("JWT_PRIVATE_KEY=" + private_pem.strip().replace("\n", "\\n"))
    print("JWT_PUBLIC_KEY=" + public_pem.strip().replace("\n", "\\n"))


if __name__ == "__main__":
    if sys.argv[1:] == ["keygen"]:
        _keygen()
    else:
        sys.exit("usage: python -m common.tokens keygen")
