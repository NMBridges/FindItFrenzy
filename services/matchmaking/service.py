import asyncio
import json
import logging
import uuid

import grpc

from common import bus, db
from common.game import SOLO_LIMITS
from common.gen import lobby_pb2, matchmaking_pb2, matchmaking_pb2_grpc
from services.matchmaking import clients, queue

log = logging.getLogger("find_it_frenzy.matchmaking")


async def _events(routing_key: str, context):
    stream = bus.watch([routing_key])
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


class MatchmakingService(matchmaking_pb2_grpc.MatchmakingServicer):
    async def JoinQueue(self, request, context):
        return await queue.join(context, request.user_id)

    async def LeaveQueue(self, request, context):
        return await queue.leave(context, request.user_id)

    async def StartSolo(self, request, context):
        if request.difficulty not in SOLO_LIMITS:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            if await conn.fetchval("SELECT 1 FROM users WHERE id = $1", user_id) is None:
                await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
        created = await clients.lobby.Create(
            lobby_pb2.CreateRequest(
                kind="solo",
                user_ids=[str(user_id)],
                difficulty=request.difficulty,
            )
        )
        await bus.publish_user(user_id, "ready", {"game_id": created.lobby_id, "solo": True})
        log.info("solo lobby %s ready", created.lobby_id)
        return matchmaking_pb2.Empty()

    async def Watch(self, request, context):
        async for body in _events(f"user.{request.user_id}", context):
            yield matchmaking_pb2.GameEvent(
                type=body.get("kind") or "",
                payload_json=json.dumps(body.get("payload") or {}),
            )
