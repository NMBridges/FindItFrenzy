"""What the global gateway and the cell gateways share: rate limits, gRPC errors as HTTP errors,
player sockets, and service-token checks on /internal routes."""

import os
import time
from collections import defaultdict, deque

import grpc
from fastapi import HTTPException, Request, WebSocket
from starlette.websockets import WebSocketState

from common import tokens

HITS: dict[str, deque] = defaultdict(deque)
GRPC_STATUS = {
    grpc.StatusCode.INVALID_ARGUMENT: 400,
    grpc.StatusCode.UNAUTHENTICATED: 401,
    grpc.StatusCode.PERMISSION_DENIED: 403,
    grpc.StatusCode.NOT_FOUND: 404,
    grpc.StatusCode.ALREADY_EXISTS: 409,
    grpc.StatusCode.FAILED_PRECONDITION: 409,
    grpc.StatusCode.RESOURCE_EXHAUSTED: 429,
    grpc.StatusCode.UNAVAILABLE: 503,
}
UNAUTHORIZED = 4401


def web_origins() -> list[str]:
    raw = os.environ.get("WEB_ORIGIN", "http://localhost:5173")
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


def limit(key: str, count: int, window: float = 60) -> None:
    now = time.time()
    bucket = HITS[key]
    while bucket and bucket[0] < now - window:
        bucket.popleft()
    if len(bucket) >= count:
        raise HTTPException(status_code=429, detail="Too many requests.")
    bucket.append(now)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def rpc(awaitable):
    try:
        return await awaitable
    except grpc.aio.AioRpcError as exc:
        raise HTTPException(status_code=GRPC_STATUS.get(exc.code(), 500), detail=exc.details() or "Request failed.") from exc


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return ""
    return header.split(" ", 1)[1].strip()


def bearer(request: Request) -> dict:
    try:
        return tokens.decode_access(bearer_token(request))
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Sign in required.") from exc


def service(audience: str):
    """A dependency that admits only callers holding a service token for `audience`. Returns its claims."""

    def check(request: Request) -> dict:
        try:
            return tokens.verify_service(bearer_token(request), audience)
        except Exception as exc:
            # The cell logs this detail. The message distinguishes a bad secret, a future iat, and a missing header.
            raise HTTPException(status_code=401, detail=f"Service token required: {exc}") from exc

    return check


async def accept(websocket: WebSocket, origins: list[str] | None = None):
    """Accepts a player's socket and returns their claims, or closes it and returns None."""
    origin = (websocket.headers.get("origin") or "").rstrip("/")
    allowed = origins is None or not origin or origin in origins
    try:
        claims = tokens.decode_access(websocket.query_params.get("access_token", "")) if allowed else None
    except Exception:
        claims = None
    # A close code only reaches the browser on an accepted socket.
    await websocket.accept()
    if claims is None:
        await websocket.close(code=UNAUTHORIZED)
    return claims


def socket_open(websocket: WebSocket) -> bool:
    return websocket.client_state == WebSocketState.CONNECTED
