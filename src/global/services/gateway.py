"""The global API. Accounts, matchmaking, ratings and round history live here; lobbies live in cells.

A player's lobby socket goes straight to the cell running the lobby, at the gateway_url this API
returns with the lobby's credentials. Cells call /internal/* with service tokens to report results,
violations, closed lobbies and heartbeats.
"""

import asyncio
import json
import logging
import os
import uuid

import grpc
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from common import cell, edge, store, tokens
from common.edge import bearer, client_ip, limit, rpc
from common.observe import drop_presence, touch_presence
from utils.gen import (
    account_pb2,
    account_pb2_grpc,
    leaderboard_pb2,
    leaderboard_pb2_grpc,
    matchmaking_pb2,
    matchmaking_pb2_grpc,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.gateway")

ACCOUNT = os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")
MATCHMAKING = os.environ.get("MATCHMAKING_GRPC", "127.0.0.1:50052")
LEADERBOARD = os.environ.get("LEADERBOARD_GRPC", "127.0.0.1:50053")
# How long a lobby list waits for each cell. A cell that is slower is left out of the list.
FANOUT_TIMEOUT = 3.0


class Credentials(BaseModel):
    email: str
    password: str
    display_name: str = ""


class LoginBody(BaseModel):
    email: str
    password: str


class QueueBody(BaseModel):
    region: str = ""


class SoloBody(BaseModel):
    difficulty: str
    region: str = ""


class LobbyBody(BaseModel):
    # Names the time limit of an open lobby's rounds. Empty takes the default.
    difficulty: str = ""
    region: str = ""


class HeartbeatBody(BaseModel):
    cell_id: str
    region: str
    gateway_url: str = ""
    internal_url: str
    lobby_cap: int
    draining: bool = False
    open_lobbies: int = 0
    participants: int = 0
    scan_backlog: int = 0
    live_rounds: int = 0


class ViolationBody(BaseModel):
    user_id: str
    round_id: str
    reason: str


def presented_access(request: Request) -> str:
    return edge.bearer_token(request)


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


def region_of(raw: str) -> str:
    return raw.strip().lower()[:32]


app = FastAPI()
# FastAPI runs bearer once per request, so a handler that also asks for signed_in gets the same claims.
signed_in = Depends(bearer)
api = APIRouter(prefix="/api", dependencies=[signed_in])
# Routes here skip the access-token check. Sockets check their own token from the query string.
public = APIRouter(prefix="/api")
internal = APIRouter(prefix="/internal")
from_cell = Depends(edge.service(tokens.GLOBAL))
app.add_middleware(
    CORSMiddleware,
    allow_origins=edge.web_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup() -> None:
    app.state.account = account_pb2_grpc.AccountStub(grpc.aio.insecure_channel(ACCOUNT))
    app.state.matchmaking = matchmaking_pb2_grpc.MatchmakingStub(grpc.aio.insecure_channel(MATCHMAKING))
    app.state.board = leaderboard_pb2_grpc.LeaderboardStub(grpc.aio.insecure_channel(LEADERBOARD))


@public.get("/health")
async def health():
    return {"ok": True}


@public.post("/auth/register")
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


@public.post("/auth/login")
async def login(body: LoginBody, request: Request, response: Response):
    limit(f"login:{client_ip(request)}", 10)
    pair = await rpc(app.state.account.Login(account_pb2.LoginRequest(email=body.email, password=body.password)))
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@public.post("/auth/guest")
async def guest(request: Request, response: Response):
    limit(f"guest:{client_ip(request)}", 30)
    pair = await rpc(app.state.account.IssueGuest(account_pb2.Empty()))
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@public.post("/auth/refresh")
async def refresh(request: Request, response: Response):
    raw = request.cookies.get("refresh_token", "")
    pair = await rpc(app.state.account.Refresh(account_pb2.RefreshRequest(refresh_token=raw)))
    set_refresh(response, pair.refresh_token, pair.kind)
    return public_user(pair)


@public.post("/auth/logout")
async def logout(request: Request, response: Response):
    raw = request.cookies.get("refresh_token", "")
    await rpc(app.state.account.Logout(account_pb2.LogoutRequest(refresh_token=raw)))
    response.delete_cookie("refresh_token", path="/api/auth")
    return {"ok": True}


@api.get("/me")
async def me(claims: dict = signed_in):
    user = await rpc(app.state.account.GetUser(account_pb2.GetUserRequest(user_id=claims["sub"])))
    return user_from_record(user)


@public.get("/cells")
async def list_cells(request: Request):
    """Healthy cells taking lobbies, one per region at most, for the browser to ping."""
    limit(f"cells:{client_ip(request)}", 30)
    result = await rpc(app.state.matchmaking.ListCells(matchmaking_pb2.Empty()))
    regions: dict[str, dict] = {}
    for row in result.cells:
        if row.healthy and row.status == "active" and row.region not in regions:
            regions[row.region] = {"cell_id": row.cell_id, "region": row.region, "gateway_url": row.gateway_url}
    return {"cells": list(regions.values())}


@api.post("/queue")
async def join_queue(body: QueueBody | None = None, claims: dict = signed_in):
    limit(f"queue:{claims['sub']}", 20)
    region = region_of(body.region) if body else ""
    event = await rpc(app.state.matchmaking.JoinQueue(matchmaking_pb2.UserRequest(user_id=claims["sub"], region=region)))
    return {"type": event.type}


@api.delete("/queue")
async def leave_queue(claims: dict = signed_in):
    event = await rpc(app.state.matchmaking.LeaveQueue(matchmaking_pb2.UserRequest(user_id=claims["sub"])))
    return {"type": event.type}


@api.post("/solo")
async def start_solo(body: SoloBody, claims: dict = signed_in):
    limit(f"solo:{claims['sub']}", 10)
    await rpc(
        app.state.matchmaking.StartSolo(
            matchmaking_pb2.StartSoloRequest(
                user_id=claims["sub"], difficulty=body.difficulty, region=region_of(body.region)
            )
        )
    )
    return {}


@api.get("/rounds")
async def list_rounds(before_id: str = "", limit: int = 20, mode: str = "", claims: dict = signed_in):
    result = await rpc(
        app.state.board.ListRounds(
            leaderboard_pb2.ListRoundsRequest(user_id=claims["sub"], before_id=before_id, limit=limit, mode=mode)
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
                "has_frame": row.has_frame,
            }
            for row in result.rounds
        ]
    }


async def _victory_link(round_id: str, claims: dict, part: str) -> dict:
    limit(f"victory:{claims['sub']}", 120)
    view = await rpc(
        app.state.board.GetVictory(leaderboard_pb2.VictoryRequest(round_id=round_id, user_id=claims["sub"]))
    )
    key = view.frame_key if part == "frame" else view.outline_key
    if not view.allowed or not key:
        raise HTTPException(status_code=404, detail=f"No victory {part}.")
    # A short link straight to storage, so frames never pass through this API.
    return {"url": await asyncio.to_thread(store.link, store.public(), key), "expires_in": store.LINK_SECONDS}


@api.get("/rounds/{round_id}/frame")
async def frame(round_id: str, claims: dict = signed_in):
    return await _victory_link(round_id, claims, "frame")


@api.get("/rounds/{round_id}/outline")
async def outline(round_id: str, claims: dict = signed_in):
    return await _victory_link(round_id, claims, "outline")


@public.get("/leaderboard")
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


async def _cell_lobbies(row, user_id: str) -> list[dict]:
    try:
        answer = await asyncio.wait_for(
            cell.to_cell(row.internal_url, row.cell_id, "GET", f"/internal/users/{user_id}/lobbies"),
            timeout=FANOUT_TIMEOUT,
        )
    except Exception as exc:
        log.warning("lobby list from %s failed: %s", row.cell_id, exc)
        return []
    return answer.get("lobbies") or []


@api.get("/lobbies")
async def list_lobbies(claims: dict = signed_in):
    limit(f"lobbies:{claims['sub']}", 60)
    result = await rpc(app.state.matchmaking.ListCells(matchmaking_pb2.Empty()))
    found = await asyncio.gather(*(_cell_lobbies(row, claims["sub"]) for row in result.cells))
    lobbies = [lobby for batch in found for lobby in batch]
    lobbies.sort(key=lambda lobby: lobby.get("created_at") or "", reverse=True)
    return {"lobbies": lobbies}


@api.post("/lobbies")
async def create_lobby(body: LobbyBody | None = None, claims: dict = signed_in):
    if claims.get("kind") != "account":
        raise HTTPException(status_code=403, detail="Create an account to make a lobby.")
    limit(f"lobby:{claims['sub']}", 10)
    placed = await rpc(
        app.state.matchmaking.CreateOpen(
            matchmaking_pb2.CreateOpenRequest(
                user_id=claims["sub"],
                display_name=claims.get("name") or "",
                difficulty=body.difficulty if body else "",
                region=region_of(body.region) if body else "",
            )
        )
    )
    return {"lobby_id": placed.lobby_id, "gateway_url": placed.gateway_url}


@api.post("/lobbies/{lobby_id}/credentials")
async def lobby_credentials(lobby_id: str, claims: dict = signed_in):
    limit(f"join:{claims['sub']}", 10)
    try:
        uuid.UUID(lobby_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Lobby not found.") from exc
    home = await rpc(app.state.matchmaking.Locate(matchmaking_pb2.LocateRequest(lobby_id=lobby_id)))
    try:
        creds = await cell.to_cell(
            home.internal_url,
            home.cell_id,
            "POST",
            f"/internal/lobbies/{lobby_id}/credentials",
            {"user_id": claims["sub"], "display_name": claims.get("name") or ""},
        )
    except cell.CallFailed as exc:
        if exc.permanent:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
        log.warning("cell %s unreachable for credentials: %s", home.cell_id, exc)
        raise HTTPException(status_code=503, detail="That lobby is unreachable right now.") from exc
    return {"url": creds["url"], "token": creds["token"], "gateway_url": home.gateway_url}


async def _pump(websocket: WebSocket, call, who: str) -> None:
    try:
        async for event in call:
            if not edge.socket_open(websocket):
                return
            payload = json.loads(event.payload_json or "{}")
            await websocket.send_json({"type": event.type, **payload})
    except grpc.aio.AioRpcError as exc:
        if exc.code() == grpc.StatusCode.CANCELLED or not edge.socket_open(websocket):
            return
        log.warning("watch for %s dropped: %s", who, exc.code())
    except asyncio.CancelledError:
        return
    # A socket with no stream behind it delivers nothing, so close it and let the browser reconnect.
    if edge.socket_open(websocket):
        await websocket.close(code=1012)


async def _presence(user_id: str, connection_id: str) -> None:
    try:
        while True:
            await touch_presence(user_id, connection_id)
            await asyncio.sleep(10)
    finally:
        await drop_presence(user_id, connection_id)


@public.websocket("/matchmaking/ws")
async def matchmaking_ws(websocket: WebSocket):
    claims = await edge.accept(websocket)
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


@internal.post("/rounds/{round_id}/frame")
async def stored_frame(round_id: str, caller: dict = from_cell):
    await rpc(
        app.state.board.AttachFrame(
            leaderboard_pb2.AttachFrameRequest(cell_id=caller["iss"], round_id=round_id)
        )
    )
    return {}


@internal.post("/results")
async def results(request: Request, caller: dict = from_cell):
    body = await request.json()
    answer = await rpc(
        app.state.board.Ingest(leaderboard_pb2.IngestRequest(cell_id=caller["iss"], result_json=json.dumps(body)))
    )
    return {"ratings": json.loads(answer.ratings_json or "{}")}


@internal.post("/violations")
async def violations(body: ViolationBody, caller: dict = from_cell):
    await rpc(
        app.state.account.AddViolation(
            account_pb2.AddViolationRequest(user_id=body.user_id, round_id=body.round_id, reason=body.reason)
        )
    )
    return {}


@internal.post("/cells/heartbeat")
async def heartbeat(body: HeartbeatBody, caller: dict = from_cell):
    if body.cell_id != caller["iss"]:
        raise HTTPException(status_code=403, detail="A cell can only beat for itself.")
    await rpc(app.state.matchmaking.Heartbeat(matchmaking_pb2.HeartbeatRequest(**body.model_dump())))
    return {}


@internal.post("/lobbies/{lobby_id}/closed")
async def lobby_closed(lobby_id: str, caller: dict = from_cell):
    await rpc(app.state.matchmaking.LobbyClosed(matchmaking_pb2.LobbyClosedRequest(lobby_id=lobby_id, cell_id=caller["iss"])))
    return {}


app.include_router(public)
app.include_router(api)
app.include_router(internal)


def main() -> None:
    import uvicorn

    uvicorn.run("services.gateway:app", host="0.0.0.0", port=8000, reload=False)


if __name__ == "__main__":
    main()
