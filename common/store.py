"""Object storage client. Dev and prod use this module and differ only by environment.

Host dev, `scripts/dev.sh`: leave the variables unset. The defaults below are the
MinIO server that dev.sh starts on 127.0.0.1:9000.

Compose dev, `docker-compose.yml`: set them on the gateway service and the scanner
service. STORAGE_ENDPOINT is minio:9000 and STORAGE_PUBLIC_ENDPOINT is localhost:9000, the
address browsers fetch presigned links from. Leave STORAGE_SECURE, STORAGE_REGION, and
STORAGE_VIRTUAL_STYLE unset.

Prod, Railway: set them on the global API, the leaderboard and every cell's scanner.
    STORAGE_ENDPOINT=t3.storageapi.dev
    STORAGE_ACCESS_KEY    bucket ACCESS_KEY_ID
    STORAGE_SECRET_KEY    bucket SECRET_ACCESS_KEY
    STORAGE_BUCKET        bucket BUCKET
    STORAGE_SECURE=1
    STORAGE_REGION=auto
    STORAGE_VIRTUAL_STYLE=1

Every cell writes to the one global bucket under victory/{round_id}. Round ids are random
UUIDs, so cells never pick the same key, and a write never replaces an object that exists.
New objects are tagged state=pending. The leaderboard retags a frame state=kept once the
round's result arrives, and a lifecycle rule (scripts/storage_setup.py) deletes pending
objects after a week, which clears frames of rounds whose result never arrived.
"""

import os
from datetime import timedelta

import urllib3
from minio import Minio
from minio.commonconfig import Tags
from minio.error import S3Error

PREFIX = "victory/"
LEGACY_PREFIXES = ("victory_frames/", "victory_outlines/")
LINK_SECONDS = 300


class Collision(Exception):
    """Another lobby already stored an object under this key."""


def bucket() -> str:
    return os.environ.get("STORAGE_BUCKET", "finditfrenzy")


def frame_key(round_id) -> str:
    return f"{PREFIX}{round_id}.jpg"


def outline_key(round_id) -> str:
    return f"{PREFIX}{round_id}.json"


def _region() -> str | None:
    return os.environ.get("STORAGE_REGION", "").strip() or None


def _client(endpoint: str, secure: bool, region: str | None, http=None) -> Minio:
    store = Minio(
        endpoint,
        access_key=os.environ.get("STORAGE_ACCESS_KEY", "house"),
        secret_key=os.environ.get("STORAGE_SECRET_KEY", "househunt-secret"),
        secure=secure,
        region=region,
        http_client=http,
    )
    if os.environ.get("STORAGE_VIRTUAL_STYLE", "0") == "1":
        store.enable_virtual_style_endpoint()
    return store


def connect(timeout: float | None = None) -> Minio:
    """`timeout` bounds each request, and turns off urllib3's own retries so the caller decides."""
    http = None
    if timeout is not None:
        http = urllib3.PoolManager(
            timeout=urllib3.Timeout(connect=timeout, read=timeout),
            retries=False,
            maxsize=10,
        )
    return _client(
        os.environ.get("STORAGE_ENDPOINT", "127.0.0.1:9000"),
        os.environ.get("STORAGE_SECURE", "0") == "1",
        _region(),
        http,
    )


def public() -> Minio:
    """Signs links for browsers, with the address they can reach. Signing makes no request."""
    endpoint = os.environ.get("STORAGE_PUBLIC_ENDPOINT", "").strip() or os.environ.get(
        "STORAGE_ENDPOINT", "127.0.0.1:9000"
    )
    secure = os.environ.get("STORAGE_PUBLIC_SECURE", os.environ.get("STORAGE_SECURE", "0")) == "1"
    # A known region keeps the client from asking the bucket for its location first.
    return _client(endpoint, secure, _region() or "us-east-1")


def link(store: Minio, key: str) -> str:
    return store.presigned_get_object(bucket(), key, expires=timedelta(seconds=LINK_SECONDS))


def put_once(store: Minio, key: str, data: bytes, content_type: str, lobby_id: str) -> None:
    """Writes an object that must not exist yet. A repeat of our own earlier write counts as done."""
    headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(data)),
        "If-None-Match": "*",
        "x-amz-tagging": "state=pending",
        "x-amz-meta-lobby": lobby_id,
    }
    try:
        store._put_object(bucket(), key, data, headers=headers)
    except S3Error as exc:
        if exc.code != "PreconditionFailed":
            raise
        existing = store.stat_object(bucket(), key)
        owner = (existing.metadata or {}).get("x-amz-meta-lobby") or (existing.metadata or {}).get("X-Amz-Meta-Lobby")
        if owner != lobby_id:
            raise Collision(f"{key} belongs to lobby {owner}") from exc


def keep(store: Minio, *keys: str) -> None:
    """Exempts objects from the pending lifecycle rule."""
    tags = Tags.new_object_tags()
    tags["state"] = "kept"
    for key in keys:
        if key.startswith(PREFIX):
            store.set_object_tags(bucket(), key, tags)
