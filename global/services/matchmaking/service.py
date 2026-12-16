import asyncio
import json
import logging
import uuid

import grpc

from common import bus, cell, db
from common.game import SOLO_LIMITS
from common.gen import matchmaking_pb2, matchmaking_pb2_grpc
from services.matchmaking import cells, queue

log = logging.getLogger("find_it_frenzy.matchmaking")


async def _events(user_id: str, context):
    bound = asyncio.Event()
    stream = bus.watch([f"user.{user_id}"], bound)
    pending = asyncio.create_task(stream.__anext__())
    try:
        # Read the queue only after the queue is bound, so a match made in between is not missed.
        waiter = asyncio.create_task(bound.wait())
        try:
            await asyncio.wait({waiter, pending}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        try:
            for body in await queue.current(uuid.UUID(user_id)):
                yield body
        except ValueError:
            return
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


def _cell_info(row) -> matchmaking_pb2.CellInfo:
    return matchmaking_pb2.CellInfo(
        cell_id=row["cell_id"],
        region=row["region"],
        gateway_url=row["gateway_url"],
        internal_url=row["internal_url"],
        status=row["status"],
        healthy=bool(row["healthy"]),
        open_lobbies=row["open_lobbies"],
        lobby_cap=row["lobby_cap"],
        participants=row["participants"],
        scan_backlog=row["scan_backlog"],
        live_rounds=row["live_rounds"],
    )


async def _uuid(context, raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")


class MatchmakingService(matchmaking_pb2_grpc.MatchmakingServicer):
    async def JoinQueue(self, request, context):
        return await queue.join(context, request.user_id, request.region)

    async def LeaveQueue(self, request, context):
        return await queue.leave(context, request.user_id)

    async def StartSolo(self, request, context):
        if request.difficulty not in SOLO_LIMITS:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        user_id = await _uuid(context, request.user_id)
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                name = await conn.fetchval("SELECT display_name FROM users WHERE id = $1", user_id)
                if name is None:
                    await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
                # The player hears "ready" on their matchmaking socket once the lobby exists.
                await queue.create_match(conn, "solo", [(user_id, name)], request.difficulty, request.region)
        return matchmaking_pb2.Empty()

    async def Watch(self, request, context):
        async for body in _events(request.user_id, context):
            yield matchmaking_pb2.GameEvent(
                type=body.get("kind") or "",
                payload_json=json.dumps(body.get("payload") or {}),
            )

    async def CreateOpen(self, request, context):
        user_id = await _uuid(context, request.user_id)
        if request.difficulty and request.difficulty not in SOLO_LIMITS:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        async with db.pool().acquire() as conn:
            try:
                target = await cells.place(conn, request.region)
            except cells.NoCell:
                await context.abort(grpc.StatusCode.UNAVAILABLE, "No room for a new lobby right now.")
        try:
            lobby_id = await cells.create_in(
                target, "open", [(user_id, request.display_name)], request.difficulty or None, str(uuid.uuid4())
            )
        except cell.CallFailed as exc:
            log.warning("cell %s could not make a lobby: %s", target["cell_id"], exc)
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Could not make the lobby.")
        return matchmaking_pb2.PlacedLobby(
            lobby_id=str(lobby_id), cell_id=target["cell_id"], gateway_url=target["gateway_url"]
        )

    async def Locate(self, request, context):
        lobby_id = await _uuid(context, request.lobby_id)
        async with db.pool().acquire() as conn:
            row = await cells.locate(conn, lobby_id)
        if row is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        return _cell_info(row)

    async def ListCells(self, request, context):
        async with db.pool().acquire() as conn:
            rows = await cells.listed(conn)
        return matchmaking_pb2.CellList(cells=[_cell_info(row) for row in rows])

    async def Heartbeat(self, request, context):
        if not request.cell_id or not request.internal_url:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "A cell needs an id and an internal URL.")
        async with db.pool().acquire() as conn:
            await cells.heartbeat(conn, request)
        return matchmaking_pb2.Empty()

    async def LobbyClosed(self, request, context):
        lobby_id = await _uuid(context, request.lobby_id)
        async with db.pool().acquire() as conn:
            await cells.closed(conn, lobby_id, request.cell_id)
        return matchmaking_pb2.Empty()
