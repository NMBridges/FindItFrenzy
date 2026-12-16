import json
import logging
import uuid

import grpc

from common import db
from common.game import SOLO_LIMITS, iso
from common.gen import lobby_pb2, lobby_pb2_grpc
from common.livekit import PUBLIC_URL, rooms
from services.lobby.events import replay
from services.lobby.lobby import Lobby

log = logging.getLogger("find_it_frenzy.lobby")

MAX_MEMBERS = 8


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
                        SELECT array_agg(COALESCE(other.display_name, 'Player') ORDER BY other.display_name)
                        FROM lobby_members other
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


def _lobby_info(lobby: Lobby) -> lobby_pb2.LobbyInfo:
    return lobby_pb2.LobbyInfo(
        lobby_id=str(lobby.id),
        kind=lobby.row["kind"],
        status=lobby.row["status"],
        pool=lobby.row["pool"] or "",
    )


def _game_event(body: dict) -> lobby_pb2.GameEvent:
    return lobby_pb2.GameEvent(
        type=body.get("kind") or "",
        payload_json=json.dumps(body.get("payload") or {}),
        seq=int(body.get("seq") or 0),
        user_id=body.get("user_id") or "",
    )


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
        if request.kind in ("open", "solo") and request.difficulty and request.difficulty not in SOLO_LIMITS:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        lobby = await Lobby.create(
            request.kind,
            request.pool or None,
            user_ids,
            request.difficulty or None,
            names=list(request.display_names),
            key=request.idempotency_key or None,
        )
        try:
            await rooms.create(lobby.id)
        except Exception:
            log.exception("could not create room %s", lobby.id)
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Could not open a call for the lobby.")
        log.info("lobby %s %s", lobby.id, request.kind)
        return _lobby_info(lobby)

    async def GetCredentials(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        lobby = await Lobby.find(lobby_id)
        if lobby is None or not lobby.open:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        if not await lobby.is_member(user_id):
            # Anyone with the link may join an open lobby, until it is full.
            if lobby.row["kind"] != "open":
                await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
            if not await lobby.add_member(user_id, MAX_MEMBERS, request.display_name):
                await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "That lobby is full.")
            log.info("lobby %s joined by %s", lobby.id, user_id)
        return lobby_pb2.JoinCredentials(url=PUBLIC_URL, token=rooms.player_token(user_id, lobby.id))

    async def ListForUser(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        return lobby_pb2.LobbyList(lobbies=await _summaries(user_id))

    async def Replay(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
            user_id = uuid.UUID(request.user_id) if request.user_id else None
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        lobby = await Lobby.find(lobby_id)
        if lobby is None or (user_id is not None and not await lobby.is_member(user_id)):
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        events, last = await replay(lobby_id, user_id, request.after_seq)
        return lobby_pb2.EventList(events=[_game_event(body) for body in events], last_seq=last)
