import base64
import hashlib
import hmac
import os
import time


def ice_servers(user_id: str) -> list[dict]:
    host = os.environ.get("TURN_PUBLIC_HOST", "127.0.0.1")
    secret = os.environ.get("TURN_SECRET", "dev-turn-secret")
    expiry = int(time.time()) + 300
    username = f"{expiry}:{user_id}"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    credential = base64.b64encode(digest).decode()
    return [
        {"urls": [f"stun:{host}:3478"]},
        {
            "urls": [
                f"turn:{host}:3478?transport=udp",
                f"turn:{host}:3478?transport=tcp",
                f"turns:{host}:5349?transport=tcp",
            ],
            "username": username,
            "credential": credential,
        },
    ]
