import asyncio
import json
import logging
import uuid
from datetime import timedelta

import grpc

from common import bus, db
from common.game import COUNTDOWN_SECONDS, SOLO_LIMITS, iso, play_payload
from common.gen import lobby_pb2, lobby_pb2_grpc
from common.livekit import PUBLIC_URL, rooms
from services.lobby.lobby import Lobby
from services.lobby.round import Round

log = logging.getLogger("find_it_frenzy.lobby")

MAX_MEMBERS = 8
_PAGE = 20
_PAGE_MAX = 50


async def _summaries(user_id) -> list[lobby_pb2.LobbySummary]:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT l.id, l.kind, l.created_at,
                EXISTS (
                    SELECT 1 FROM rounds r WHERE r.lobby_id = l.id AND r.status <> 'resolved'
                ) AS playing,
                (
                    SELECT r.difficulty FROM rounds r
                    WHERE r.lobby_id = l.id
                    ORDER BY r.round_number DESC
                    LIMIT 1
                ) AS difficulty,
                (SELECT count(*) FROM rounds r WHERE r.lobby_id = l.id) AS rounds,
                COALESCE(
                    (
                        SELECT array_agg(u.display_name ORDER BY u.display_name)
                        FROM lobby_members other
                        JOIN users u ON u.id = other.user_id
                        WHERE other.lobby_id = l.id AND other.user_id <> $1
                    ),
                    ARRAY[]::text[]
                ) AS members
            FROM lobbies l
            JOIN lobby_members m ON m.lobby_id = l.id
            WHERE m.user_id = $1 AND l.status = 'open'
            ORDER BY l.created_at DESC
            LIMIT 50
            """,
            user_id,
        )
    return [
        lobby_pb2.LobbySummary(
            lobby_id=str(row["id"]),
            kind=row["kind"],
            status="playing" if row["playing"] else "waiting",
            difficulty=row["difficulty"] or "",
            created_at=iso(row["created_at"]) or "",
            members=[name or "" for name in row["members"]],
            rounds=row["rounds"],
        )
        for row in rows
    ]


def _info(lobby: Lobby, participants: set[str]) -> lobby_pb2.LobbyInfo:
    return lobby_pb2.LobbyInfo(
        lobby_id=str(lobby.id),
        kind=lobby.row["kind"],
        status=lobby.row["status"],
        participants=sorted(participants),
        pool=lobby.row["pool"] or "",
    )


async def _catch_up(lobby_id) -> list[dict]:
    """The events a watcher would have seen had they been there since the current round began."""
    lobby = await Lobby.find(lobby_id)
    rnd = await Round.current(lobby_id)
    if lobby is None or rnd is None:
        return []
    row = rnd.row
    play = play_payload(lobby.row, row, await lobby.members())
    events = [{"kind": "round", "payload": play}]
    if row["status"] == "counting_down":
        starts_at = row["counting_down_at"] + timedelta(seconds=COUNTDOWN_SECONDS)
        events.append(
            {
                "kind": "countdown_start",
                "payload": {"game_id": str(lobby_id), "round_id": str(rnd.id), "starts_at": iso(starts_at)},
            }
        )
    elif row["status"] == "live":
        events.append({"kind": "started", "payload": play})
    return events


async def _events(routing_keys: list[str], context, catch_up=None):
    bound = asyncio.Event()
    stream = bus.watch(routing_keys, bound)
    pending = asyncio.create_task(stream.__anext__())
    try:
        if catch_up is not None:
            # Read the state only after the queue is bound, so no event falls between the two.
            waiter = asyncio.create_task(bound.wait())
            try:
                await asyncio.wait({waiter, pending}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiter.cancel()
            for body in await catch_up():
                yield body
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
        if request.kind not in ("solo", "duel", "open"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown lobby kind.")
        try:
            user_ids = [uuid.UUID(user_id) for user_id in request.user_ids]
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if not user_ids:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "A lobby needs a player.")
        if request.kind == "open" and request.difficulty and request.difficulty not in SOLO_LIMITS:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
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
        if lobby is None or lobby.row["status"] != "open":
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        if not await lobby.is_member(user_id):
            # Anyone with the link may join an open lobby, until it is full.
            if lobby.row["kind"] != "open":
                await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
            if not await lobby.add_member(user_id, MAX_MEMBERS):
                await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "That lobby is full.")
            log.info("lobby %s joined by %s", lobby.id, user_id)
        return lobby_pb2.JoinCredentials(url=PUBLIC_URL, token=rooms.player_token(user_id, lobby.id))

    async def ListForUser(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        return lobby_pb2.LobbyList(lobbies=await _summaries(user_id))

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
        async for body in _events(keys, context, lambda: _catch_up(lobby_id)):
            yield lobby_pb2.GameEvent(type=body.get("kind") or "", payload_json=json.dumps(body.get("payload") or {}))

    async def CanViewVictoryImage(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        rnd = await Round.find(round_id)
        allowed = rnd is not None and await rnd.can_view_victory(user_id)
        return lobby_pb2.CanViewVictoryImageResponse(allowed=allowed)

    async def ListRounds(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
            before_id = uuid.UUID(request.before_id) if request.before_id else None
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if request.mode not in ("", "solo", "duel"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown mode.")
        limit = request.limit if request.limit > 0 else _PAGE
        rounds = await Round.list_for(user_id, before_id, min(limit, _PAGE_MAX), request.mode)
        return lobby_pb2.RoundList(rounds=rounds)

