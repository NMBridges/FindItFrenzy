import asyncio
import json
import logging
import os
import time
import uuid
from collections import defaultdict, deque

import grpc
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from common import bus, tokens
from common.store import bucket, connect
from common.observe import drop_presence, touch_presence
from common.gen import (
    account_pb2,
    account_pb2_grpc,
    leaderboard_pb2,
    leaderboard_pb2_grpc,
    lobby_pb2,
    lobby_pb2_grpc,
    matchmaking_pb2,
    matchmaking_pb2_grpc,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.gateway")

ACCOUNT = os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")
MATCHMAKING = os.environ.get("MATCHMAKING_GRPC", "127.0.0.1:50052")
LEADERBOARD = os.environ.get("LEADERBOARD_GRPC", "127.0.0.1:50053")
LOBBY = os.environ.get("LOBBY_GRPC", "127.0.0.1:50054")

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


class LobbyBody(BaseModel):
    # Names the time limit of an open lobby's rounds. Empty takes the default.
    difficulty: str = ""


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


def presented_access(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return ""
    return header.split(" ", 1)[1].strip()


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
    }
    return body


def user_from_record(user) -> dict:
    body = {
        "user_id": user.user_id,
        "kind": user.kind,
        "display_name": user.display_name,
    }
    if user.HasField("duel"):
        body["duel"] = {"rating": user.duel.rating, "wins": user.duel.wins, "losses": user.duel.losses}
    body["solo"] = [
        {"difficulty": row.difficulty, "wins": row.wins, "losses": row.losses}
        for row in user.solo
    ]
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
    app.state.matchmaking = matchmaking_pb2_grpc.MatchmakingStub(grpc.aio.insecure_channel(MATCHMAKING))
    app.state.board = leaderboard_pb2_grpc.LeaderboardStub(grpc.aio.insecure_channel(LEADERBOARD))
    app.state.lobby = lobby_pb2_grpc.LobbyStub(grpc.aio.insecure_channel(LOBBY))


@api.get("/health")
async def health():
    return {"ok": True}


@api.post("/auth/register")
async def register(body: Credentials, request: Request, response: Response):
    limit(f"register:{client_ip(request)}", 10)
    pair = await rpc(
        app.state.account.Register(
            account_pb2.RegisterRequest(
                email=body.email,
                password=body.password,
                display_name=body.display_name,
                access_token=presented_access(request),
                refresh_token=request.cookies.get("refresh_token", ""),
            )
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
    event = await rpc(app.state.matchmaking.JoinQueue(matchmaking_pb2.UserRequest(user_id=claims["sub"])))
    return {"type": event.type}


@api.delete("/queue")
async def leave_queue(request: Request):
    claims = bearer(request)
    event = await rpc(app.state.matchmaking.LeaveQueue(matchmaking_pb2.UserRequest(user_id=claims["sub"])))
    return {"type": event.type}


@api.post("/solo")
async def start_solo(body: SoloBody, request: Request):
    claims = bearer(request)
    limit(f"solo:{claims['sub']}", 10)
    await rpc(
        app.state.matchmaking.StartSolo(
            matchmaking_pb2.StartSoloRequest(user_id=claims["sub"], difficulty=body.difficulty)
        )
    )
    return {}


@api.get("/rounds")
async def list_rounds(request: Request, before_id: str = "", limit: int = 20, mode: str = ""):
    claims = bearer(request)
    result = await rpc(
        app.state.lobby.ListRounds(
            lobby_pb2.ListRoundsRequest(user_id=claims["sub"], before_id=before_id, limit=limit, mode=mode)
        )
    )
    return {
        "rounds": [
            {
                "round_id": row.round_id,
                "lobby_id": row.lobby_id,
                "status": row.status,
                "target": row.target,
                "kind": row.kind,
                "created_at": row.created_at,
                "user_won": row.user_won,
            }
            for row in result.rounds
        ]
    }


@api.get("/leaderboard")
async def leaderboard(limit_n: int = 20, mode: str = "duel", difficulty: str = ""):
    result = await rpc(
        app.state.board.Top(leaderboard_pb2.TopRequest(limit=limit_n, mode=mode, difficulty=difficulty))
    )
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


@api.get("/lobbies")
async def list_lobbies(request: Request):
    claims = bearer(request)
    result = await rpc(app.state.lobby.ListForUser(lobby_pb2.UserLobbiesRequest(user_id=claims["sub"])))
    return {
        "lobbies": [
            {
                "lobby_id": row.lobby_id,
                "kind": row.kind,
                "status": row.status,
                "difficulty": row.difficulty,
                "created_at": row.created_at,
                "members": list(row.members),
                "rounds": row.rounds,
            }
            for row in result.lobbies
        ]
    }


@api.post("/lobbies")
async def create_lobby(request: Request, body: LobbyBody | None = None):
    claims = bearer(request)
    if claims.get("kind") != "account":
        raise HTTPException(status_code=403, detail="Create an account to make a lobby.")
    limit(f"lobby:{claims['sub']}", 10)
    created = await rpc(
        app.state.lobby.Create(
            lobby_pb2.CreateRequest(
                kind="open",
                user_ids=[claims["sub"]],
                difficulty=body.difficulty if body else "",
            )
        )
    )
    return {"lobby_id": created.lobby_id}


@api.post("/lobbies/{lobby_id}/credentials")
async def lobby_credentials(lobby_id: str, request: Request):
    claims = bearer(request)
    limit(f"join:{claims['sub']}", 10)
    creds = await rpc(
        app.state.lobby.GetCredentials(lobby_pb2.LobbyRequest(lobby_id=lobby_id, user_id=claims["sub"]))
    )
    return {"url": creds.url, "token": creds.token}


@api.get("/lobbies/{lobby_id}/rounds/{round_id}/frame")
async def frame(lobby_id: str, round_id: str, request: Request):
    claims = bearer(request)
    view = await rpc(
        app.state.lobby.CanViewVictoryImage(
            lobby_pb2.CanViewVictoryImageRequest(round_id=round_id, user_id=claims["sub"])
        )
    )
    if not view.allowed:
        raise HTTPException(status_code=404, detail="No victory frame.")

    stored = connect()
    key = f"victory_frames/{lobby_id}/{round_id}.jpg"
    try:
        obj = await asyncio.to_thread(stored.get_object, bucket(), key)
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


@api.get("/lobbies/{lobby_id}/rounds/{round_id}/outline")
async def outline(lobby_id: str, round_id: str, request: Request):
    claims = bearer(request)
    view = await rpc(
        app.state.lobby.CanViewVictoryImage(
            lobby_pb2.CanViewVictoryImageRequest(round_id=round_id, user_id=claims["sub"])
        )
    )
    if not view.allowed:
        raise HTTPException(status_code=404, detail="No victory outline.")
    stored = connect()
    key = f"victory_outlines/{lobby_id}/{round_id}.json"
    try:
        obj = await asyncio.to_thread(stored.get_object, bucket(), key)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="No victory outline.") from exc
    try:
        raw = await asyncio.to_thread(obj.read)
    finally:
        obj.close()
        obj.release_conn()
    return json.loads(raw)


async def _accept(websocket: WebSocket):
    token = websocket.query_params.get("access_token", "")
    try:
        claims = tokens.decode_access(token)
    except Exception:
        # A close code only reaches the browser on an accepted socket.
        await websocket.accept()
        await websocket.close(code=4401)
        return None
    await websocket.accept()
    return claims


def _socket_open(websocket: WebSocket) -> bool:
    return websocket.client_state == WebSocketState.CONNECTED


async def _pump(websocket: WebSocket, call, who: str) -> None:
    try:
        async for event in call:
            if not _socket_open(websocket):
                return
            payload = json.loads(event.payload_json or "{}")
            await websocket.send_json({"type": event.type, **payload})
    except grpc.aio.AioRpcError as exc:
        if exc.code() == grpc.StatusCode.CANCELLED or not _socket_open(websocket):
            return
        log.warning("watch for %s dropped: %s", who, exc.code())
    except asyncio.CancelledError:
        return
    # A socket with no stream behind it delivers nothing, so close it and let the browser reconnect.
    if _socket_open(websocket):
        await websocket.close(code=1012)


async def _presence(user_id: str, connection_id: str) -> None:
    try:
        while True:
            await touch_presence(user_id, connection_id)
            await asyncio.sleep(10)
    finally:
        await drop_presence(user_id, connection_id)


@api.websocket("/matchmaking/ws")
async def matchmaking_ws(websocket: WebSocket):
    claims = await _accept(websocket)
    if claims is None:
        return
    call = app.state.matchmaking.Watch(matchmaking_pb2.UserRequest(user_id=claims["sub"]))
    pump_task = asyncio.create_task(_pump(websocket, call, claims["sub"]))
    presence_task = asyncio.create_task(_presence(claims["sub"], uuid.uuid4().hex))
    try:
        while True:
            incoming = await websocket.receive()
            if incoming["type"] == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("matchmaking watch failed for %s", claims["sub"])
    finally:
        presence_task.cancel()
        pump_task.cancel()
        call.cancel()
        for task in (presence_task, pump_task):
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


@api.websocket("/lobbies/{lobby_id}/ws")
async def lobby_ws(websocket: WebSocket, lobby_id: str):
    claims = await _accept(websocket)
    if claims is None:
        return
    call = app.state.lobby.Watch(lobby_pb2.WatchRequest(lobby_id=lobby_id, user_id=claims["sub"]))

    async def vote(message: dict) -> None:
        try:
            limit(f"rematch:{claims['sub']}", 20)
            await bus.publish_game(
                "rematch_vote",
                lobby_id,
                user_id=claims["sub"],
                payload={"difficulty": message.get("difficulty") or ""},
            )
        except HTTPException as exc:
            await websocket.send_json({"type": "error", "detail": exc.detail})
        except Exception:
            log.exception("rematch failed for %s", claims["sub"])
            await websocket.send_json({"type": "error", "detail": "Request failed."})

    pump_task = asyncio.create_task(_pump(websocket, call, claims["sub"]))
    try:
        while True:
            incoming = await websocket.receive()
            if incoming["type"] == "websocket.disconnect":
                break
            text = incoming.get("text")
            if not text:
                continue
            try:
                message = json.loads(text)
            except json.JSONDecodeError:
                continue
            if message.get("type") == "rematch":
                asyncio.create_task(vote(message))
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("lobby watch failed for %s", claims["sub"])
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
