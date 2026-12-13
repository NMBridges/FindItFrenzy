import asyncio
import json
import logging
import os
import time
from collections import defaultdict, deque

import grpc
import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from minio import Minio


from hh import signing, tokens, turn
from hh.gen import account_pb2, account_pb2_grpc, leaderboard_pb2, leaderboard_pb2_grpc, matchup_pb2, matchup_pb2_grpc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.gateway")

ACCOUNT = os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")
MATCHUP = os.environ.get("MATCHUP_GRPC", "127.0.0.1:50052")
LEADERBOARD = os.environ.get("LEADERBOARD_GRPC", "127.0.0.1:50053")
MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000")
MINIO_ACCESS = os.environ.get("MINIO_ACCESS_KEY", "house")
MINIO_SECRET = os.environ.get("MINIO_SECRET_KEY", "househunt-secret")
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "finditfrenzy")
MINIO_SECURE = os.environ.get("MINIO_SECURE", "0") == "1"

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


class Credentials(BaseModel):
    email: str
    password: str
    display_name: str = ""


class LoginBody(BaseModel):
    email: str
    password: str


class SoloBody(BaseModel):
    difficulty: str


class SdpBody(BaseModel):
    sdp: str
    type: str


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


def bearer(request: Request) -> dict:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in required.")
    try:
        return tokens.decode_access(header.split(" ", 1)[1].strip())
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Sign in required.") from exc


def set_refresh(response: Response, refresh: str, kind: str) -> None:
    response.set_cookie(
        "refresh_token",
        refresh,
        httponly=True,
        samesite="lax",
        secure=os.environ.get("COOKIE_SECURE") == "1",
        max_age=tokens.refresh_ttl(kind),
        path="/api/auth",
    )


def public_user(pair) -> dict:
    body = {
        "access_token": pair.access_token,
        "user_id": pair.user_id,
        "kind": pair.kind,
        "display_name": pair.display_name,
        "has_rating": pair.has_rating,
    }
    if pair.has_rating:
        body["rating"] = pair.rating
        body["wins"] = pair.wins
        body["losses"] = pair.losses
    return body


def user_from_record(user) -> dict:
    body = {
        "user_id": user.user_id,
        "kind": user.kind,
        "display_name": user.display_name,
        "has_rating": user.has_rating,
    }
    if user.has_rating:
        body["rating"] = user.rating
        body["wins"] = user.wins
        body["losses"] = user.losses
    return body


app = FastAPI()
api = APIRouter(prefix="/api")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.environ.get("WEB_ORIGIN", "http://localhost:5173")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup() -> None:
    app.state.account = account_pb2_grpc.AccountStub(grpc.aio.insecure_channel(ACCOUNT))
    app.state.matchup = matchup_pb2_grpc.MatchupStub(grpc.aio.insecure_channel(MATCHUP))
    app.state.board = leaderboard_pb2_grpc.LeaderboardStub(grpc.aio.insecure_channel(LEADERBOARD))


@api.get("/health")
async def health():
    return {"ok": True}


@api.post("/auth/register")
async def register(body: Credentials, request: Request, response: Response):
    limit(f"register:{client_ip(request)}", 10)
    pair = await rpc(
        app.state.account.Register(
            account_pb2.RegisterRequest(email=body.email, password=body.password, display_name=body.display_name)
        )
    )
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@api.post("/auth/login")
async def login(body: LoginBody, request: Request, response: Response):
    limit(f"login:{client_ip(request)}", 10)
    pair = await rpc(app.state.account.Login(account_pb2.LoginRequest(email=body.email, password=body.password)))
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@api.post("/auth/guest")
async def guest(request: Request, response: Response):
    limit(f"guest:{client_ip(request)}", 30)
    pair = await rpc(app.state.account.IssueGuest(account_pb2.Empty()))
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@api.post("/auth/refresh")
async def refresh(request: Request, response: Response):
    raw = request.cookies.get("refresh_token", "")
    pair = await rpc(app.state.account.Refresh(account_pb2.RefreshRequest(refresh_token=raw)))
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@api.post("/auth/logout")
async def logout(request: Request, response: Response):
    raw = request.cookies.get("refresh_token", "")
    await rpc(app.state.account.Logout(account_pb2.LogoutRequest(refresh_token=raw)))
    response.delete_cookie("refresh_token", path="/api/auth")
    return {"ok": True}


@api.get("/me")
async def me(request: Request):
    claims = bearer(request)
    user = await rpc(app.state.account.GetUser(account_pb2.GetUserRequest(user_id=claims["sub"])))
    return user_from_record(user)


@api.post("/queue")
async def join_queue(request: Request):
    claims = bearer(request)
    limit(f"queue:{claims['sub']}", 20)
    event = await rpc(app.state.matchup.JoinQueue(matchup_pb2.UserRequest(user_id=claims["sub"])))
    return {"type": event.type}


@api.delete("/queue")
async def leave_queue(request: Request):
    claims = bearer(request)
    event = await rpc(app.state.matchup.LeaveQueue(matchup_pb2.UserRequest(user_id=claims["sub"])))
    return {"type": event.type}


@api.post("/solo")
async def start_solo(body: SoloBody, request: Request):
    claims = bearer(request)
    limit(f"solo:{claims['sub']}", 10)
    event = await rpc(
        app.state.matchup.StartSolo(
            matchup_pb2.StartSoloRequest(user_id=claims["sub"], difficulty=body.difficulty)
        )
    )
    payload = json.loads(event.payload_json or "{}")
    payload["ice_servers"] = turn.ice_servers(claims["sub"])
    payload["type"] = event.type
    return payload


@api.get("/leaderboard")
async def leaderboard(limit_n: int = 20):
    result = await rpc(app.state.board.Top(leaderboard_pb2.TopRequest(limit=limit_n)))
    return {
        "ratings": [
            {
                "user_id": row.user_id,
                "display_name": row.display_name,
                "rating": row.rating,
                "wins": row.wins,
                "losses": row.losses,
            }
            for row in result.ratings
        ]
    }


async def _game(user_id: str, game_id: str):
    return await rpc(
        app.state.matchup.GetGame(matchup_pb2.GetGameRequest(game_id=game_id, user_id=user_id))
    )


async def _proxy_sdp(user_id: str, game_id: str, body: SdpBody, path: str):
    info = await _game(user_id, game_id)
    if not info.media_base_url:
        raise HTTPException(status_code=503, detail="The media server is not available.")
    payload = {
        "sdp": body.sdp,
        "type": body.type,
        "game_id": game_id,
        "user_id": user_id,
        "target": info.target,
        "mode": info.mode,
    }
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            f"{info.media_base_url.rstrip('/')}{path}",
            json=payload,
            headers=signing.headers(game_id, user_id),
        )
    if response.status_code >= 400:
        detail = "Could not connect to the media server."
        try:
            body_json = response.json()
            if isinstance(body_json.get("detail"), str):
                detail = body_json["detail"]
        except Exception:
            pass
        raise HTTPException(status_code=response.status_code, detail=detail)
    return response.json()


@api.post("/matches/{game_id}/offer")
async def offer(game_id: str, body: SdpBody, request: Request):
    claims = bearer(request)
    limit(f"offer:{claims['sub']}", 10)
    return await _proxy_sdp(claims["sub"], game_id, body, "/internal/offer")


@api.post("/matches/{game_id}/answer")
async def answer(game_id: str, body: SdpBody, request: Request):
    claims = bearer(request)
    limit(f"offer:{claims['sub']}", 10)
    return await _proxy_sdp(claims["sub"], game_id, body, "/internal/answer")


@api.get("/games/{game_id}/frame")
async def frame(game_id: str, request: Request):
    claims = bearer(request)
    await _game(claims["sub"], game_id)

    client = Minio(MINIO_ENDPOINT, access_key=MINIO_ACCESS, secret_key=MINIO_SECRET, secure=MINIO_SECURE)
    key = f"victory_frames/{game_id}.jpg"
    try:
        obj = await asyncio.to_thread(client.get_object, MINIO_BUCKET, key)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="No victory frame.") from exc

    def chunks():
        try:
            for chunk in obj.stream(32 * 1024):
                yield chunk
        finally:
            obj.close()
            obj.release_conn()

    return StreamingResponse(chunks(), media_type="image/jpeg")


@api.get("/games/{game_id}/outline")
async def outline(game_id: str, request: Request):
    claims = bearer(request)
    await _game(claims["sub"], game_id)
    client = Minio(MINIO_ENDPOINT, access_key=MINIO_ACCESS, secret_key=MINIO_SECRET, secure=MINIO_SECURE)
    key = f"victory_outlines/{game_id}.json"
    try:
        obj = await asyncio.to_thread(client.get_object, MINIO_BUCKET, key)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="No victory outline.") from exc
    try:
        raw = await asyncio.to_thread(obj.read)
    finally:
        obj.close()
        obj.release_conn()
    return json.loads(raw)


@api.websocket("/ws")
async def ws(websocket: WebSocket):
    token = websocket.query_params.get("access_token", "")
    try:
        claims = tokens.decode_access(token)
    except Exception:
        # A close code only reaches the browser on an accepted socket.
        await websocket.accept()
        await websocket.close(code=4401)
        return
    await websocket.accept()
    call = app.state.matchup.Watch(matchup_pb2.UserRequest(user_id=claims["sub"]))

    async def pump() -> None:
        try:
            async for event in call:
                payload = json.loads(event.payload_json or "{}")
                if event.type in ("matched", "solo"):
                    payload["ice_servers"] = turn.ice_servers(claims["sub"])
                await websocket.send_json({"type": event.type, **payload})
        except grpc.aio.AioRpcError as exc:
            log.warning("watch for %s dropped: %s", claims["sub"], exc.code())
        # A socket with no stream behind it delivers nothing, so close it and let the browser reconnect.
        await websocket.close(code=1012)

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            incoming = await websocket.receive()
            if incoming["type"] == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("watch failed for %s", claims["sub"])
    finally:
        pump_task.cancel()
        call.cancel()
        try:
            await pump_task
        except (asyncio.CancelledError, Exception):
            pass


app.include_router(api)


def main() -> None:
    import uvicorn

    uvicorn.run("services.gateway:app", host="0.0.0.0", port=8000, reload=False)


if __name__ == "__main__":
    main()
