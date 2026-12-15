"""Object storage client. Dev and prod use this module and differ only by environment.

Host dev, `scripts/dev.sh`: leave the variables unset. The defaults below are the
MinIO server that dev.sh starts on 127.0.0.1:9000.

Compose dev, `docker-compose.yml`: set them on the gateway service and the scanner
service. STORAGE_ENDPOINT is minio:9000. Leave STORAGE_SECURE, STORAGE_REGION, and
STORAGE_VIRTUAL_STYLE unset.

Prod, Railway: set them on the API service and the scanner service.
    STORAGE_ENDPOINT=t3.storageapi.dev
    STORAGE_ACCESS_KEY    bucket ACCESS_KEY_ID
    STORAGE_SECRET_KEY    bucket SECRET_ACCESS_KEY
    STORAGE_BUCKET        bucket BUCKET
    STORAGE_SECURE=1
    STORAGE_REGION=auto
    STORAGE_VIRTUAL_STYLE=1
"""

import os

from minio import Minio


def bucket() -> str:
    return os.environ.get("STORAGE_BUCKET", "finditfrenzy")


def connect() -> Minio:
    region = os.environ.get("STORAGE_REGION", "").strip() or None
    store = Minio(
        os.environ.get("STORAGE_ENDPOINT", "127.0.0.1:9000"),
        access_key=os.environ.get("STORAGE_ACCESS_KEY", "house"),
        secret_key=os.environ.get("STORAGE_SECRET_KEY", "househunt-secret"),
        secure=os.environ.get("STORAGE_SECURE", "0") == "1",
        region=region,
    )
    if os.environ.get("STORAGE_VIRTUAL_STYLE", "0") == "1":
        store.enable_virtual_style_endpoint()
    return store
