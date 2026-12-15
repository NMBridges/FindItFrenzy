import asyncio
import json
import logging
import uuid

import grpc

from common import bus, db
from common.gen import lobby_pb2, lobby_pb2_grpc
from common.livekit import PUBLIC_URL, rooms
from services.lobby.lobby import Lobby

log = logging.getLogger("find_it_frenzy.lobby")


def _info(lobby: Lobby, participants: set[str]) -> lobby_pb2.LobbyInfo:
    active = str(lobby.row["active_round"]) if lobby.row["active_round"] else ""
    return lobby_pb2.LobbyInfo(
        lobby_id=str(lobby.id),
        kind=lobby.row["kind"],
        status=lobby.row["status"],
        active_round=active,
        participants=sorted(participants),
        difficulty=lobby.row["difficulty"] or "",
        pool=lobby.row["pool"] or "",
    )


async def _events(routing_keys: list[str], context):
    stream = bus.watch(routing_keys)
    pending = None
    try:
        while not context.cancelled():
            if pending is None:
                pending = asyncio.create_task(stream.__anext__())
            try:
                body = await asyncio.wait_for(asyncio.shield(pending), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except StopAsyncIteration:
                return
            pending = None
            yield body
    except asyncio.CancelledError:
        return
    finally:
        await bus.close_watch(stream, pending)


class LobbyService(lobby_pb2_grpc.LobbyServicer):
    async def Create(self, request, context):
        if request.kind not in ("solo", "duel"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown lobby kind.")
        try:
            user_ids = [uuid.UUID(user_id) for user_id in request.user_ids]
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if not user_ids:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "A lobby needs a player.")
        lobby = await Lobby.create(request.kind, request.pool or None, user_ids, request.difficulty or None)
        await rooms.create(lobby.id)
        log.info("lobby %s %s", lobby.id, request.kind)
        return _info(lobby, set())

    async def GetCredentials(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        lobby = await Lobby.find(lobby_id)
        if lobby is None or lobby.row["status"] not in ("live", "open") or not await lobby.is_member(user_id):
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        return lobby_pb2.JoinCredentials(url=PUBLIC_URL, token=rooms.player_token(user_id, lobby.id))

    async def GetLobby(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        lobby = await Lobby.find(lobby_id)
        if lobby is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        return _info(lobby, await lobby.participants())

    async def ClearActiveRound(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
            round_id = uuid.UUID(request.round_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE lobbies
                SET active_round = NULL,
                    status = CASE WHEN status = 'closed' THEN status ELSE 'open' END,
                    open_until = CASE
                        WHEN status = 'closed' THEN open_until
                        ELSE now() + interval '5 minutes'
                    END
                WHERE id = $1 AND active_round = $2
                RETURNING *
                """,
                lobby_id,
                round_id,
            )
        if row is None:
            lobby = await Lobby.find(lobby_id)
            if lobby is None:
                await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
            return _info(lobby, await lobby.participants())
        lobby = Lobby(row)
        return _info(lobby, await lobby.participants())

    async def Watch(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        lobby = await Lobby.find(lobby_id)
        if lobby is None or not await lobby.is_member(user_id):
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        keys = [f"lobby.{lobby_id}", f"lobby.{lobby_id}.user.{user_id}"]
        async for body in _events(keys, context):
            yield lobby_pb2.GameEvent(type=body.get("kind") or "", payload_json=json.dumps(body.get("payload") or {}))

