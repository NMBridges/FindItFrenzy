"""A cell's front door.

Players open lobby sockets at /cell/lobbies/{id}/ws with the access token the global API gave
them. The token is checked here against the public key, so a cell keeps serving its lobbies
while the global layer is down. /cell/ping lets browsers measure which region is nearest.

The global layer calls /internal/* with a service token addressed to this cell, to make
lobbies, hand out call credentials, and list a player's lobbies here.
"""

import asyncio
import json
import logging
import os

import grpc
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from common import bus, cell, edge
from common.gen import lobby_pb2, lobby_pb2_grpc
from services.hub import Closed, Hub

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.cell_gateway")

LOBBY = os.environ.get("LOBBY_GRPC", "127.0.0.1:50054")
REPLAY_TIMEOUT = 5.0
# Tells the browser the lobby is gone or not theirs, so it stops reconnecting.
LOBBY_GONE = 4404


class CreateBody(BaseModel):
    kind: str
    user_ids: list[str]
    display_names: list[str] = []
    difficulty: str = ""
    idempotency_key: str = ""


class CredentialsBody(BaseModel):
    user_id: str
    display_name: str = ""


app = FastAPI()
public = APIRouter(prefix="/cell")
internal = APIRouter(prefix="/internal", dependencies=[Depends(edge.service(cell.CELL_ID))])
app.add_middleware(
    CORSMiddleware,
    allow_origins=edge.web_origins(),
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup() -> None:
    app.state.lobby = lobby_pb2_grpc.LobbyStub(grpc.aio.insecure_channel(LOBBY))
    app.state.hub = Hub(_replay)


async def _replay(lobby_id: str, user_id: str, after_seq: int) -> tuple[list[dict], int]:
    result = await app.state.lobby.Replay(
        lobby_pb2.ReplayRequest(lobby_id=lobby_id, user_id=user_id, after_seq=after_seq),
        timeout=REPLAY_TIMEOUT,
    )
    events = [
        {
            "kind": event.type,
            "lobby_id": lobby_id,
            "user_id": event.user_id or None,
            "payload": json.loads(event.payload_json or "{}"),
            "seq": event.seq,
        }
        for event in result.events
    ]
    return events, result.last_seq


@public.get("/ping")
async def ping(response: Response):
    response.headers["cache-control"] = "no-store"
    return {"cell_id": cell.CELL_ID, "region": cell.REGION}


@public.get("/health")
async def health():
    return {"ok": True, "cell_id": cell.CELL_ID}


async def _forward(websocket: WebSocket, sub) -> None:
    try:
        async for body in sub:
            if not edge.socket_open(websocket):
                return
            message = {"type": body.get("kind") or "", **(body.get("payload") or {})}
            if body.get("seq"):
                message["seq"] = body["seq"]
            await websocket.send_json(message)
    except asyncio.CancelledError:
        return
    except Exception:
        log.warning("lobby socket for %s failed", sub.user_id, exc_info=True)
    # The feed ended or the socket fell behind. The browser reconnects and resumes from the log.
    if edge.socket_open(websocket):
        await websocket.close(code=1012)


@public.websocket("/lobbies/{lobby_id}/ws")
async def lobby_ws(websocket: WebSocket, lobby_id: str):
    claims = await edge.accept(websocket, edge.web_origins())
    if claims is None:
        return
    try:
        after = max(0, int(websocket.query_params.get("after", "0")))
    except ValueError:
        after = 0
    try:
        sub = await app.state.hub.subscribe(lobby_id, claims["sub"], after)
    except grpc.aio.AioRpcError as exc:
        gone = exc.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.INVALID_ARGUMENT)
        if not gone:
            log.warning("replay for %s failed: %s", claims["sub"], exc.code())
        await websocket.close(code=LOBBY_GONE if gone else 1012)
        return
    except Closed:
        await websocket.close(code=1012)
        return

    async def vote(message: dict) -> None:
        try:
            edge.limit(f"rematch:{claims['sub']}", 20)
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

    pump_task = asyncio.create_task(_forward(websocket, sub))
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
        app.state.hub.leave(sub)
        pump_task.cancel()
        try:
            await pump_task
        except (asyncio.CancelledError, Exception):
            pass


@internal.post("/lobbies")
async def create_lobby(body: CreateBody):
    created = await edge.rpc(
        app.state.lobby.Create(
            lobby_pb2.CreateRequest(
                kind=body.kind,
                user_ids=body.user_ids,
                display_names=body.display_names,
                difficulty=body.difficulty,
                idempotency_key=body.idempotency_key,
            )
        )
    )
    return {"lobby_id": created.lobby_id, "kind": created.kind}


@internal.post("/lobbies/{lobby_id}/credentials")
async def credentials(lobby_id: str, body: CredentialsBody):
    creds = await edge.rpc(
        app.state.lobby.GetCredentials(
            lobby_pb2.LobbyRequest(lobby_id=lobby_id, user_id=body.user_id, display_name=body.display_name)
        )
    )
    return {"url": creds.url, "token": creds.token}


@internal.get("/users/{user_id}/lobbies")
async def user_lobbies(user_id: str):
    result = await edge.rpc(app.state.lobby.ListForUser(lobby_pb2.UserLobbiesRequest(user_id=user_id)))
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


app.include_router(public)
app.include_router(internal)


def main() -> None:
    import uvicorn

    uvicorn.run(
        "services.cell_gateway:app", host="0.0.0.0", port=int(os.environ.get("CELL_GATEWAY_PORT", "8100")), reload=False
    )


if __name__ == "__main__":
    main()
