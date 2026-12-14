import asyncio
import json
import os
import uuid
from collections import defaultdict

import grpc
from livekit import api

from hh import db
from hh.gen import account_pb2_grpc, leaderboard_pb2_grpc, matchup_pb2, matchup_pb2_grpc
from services.matching.events import advisory_key, ended_payload, event, play_payload
from services.matching.livekit import LIVEKIT_KEY, LIVEKIT_PUBLIC_URL, LIVEKIT_SECRET, LiveKitMixin
from services.matching.queue import QueueMixin
from services.matching.rounds import RoundMixin


class MatchupService(QueueMixin, RoundMixin, LiveKitMixin, matchup_pb2_grpc.MatchupServicer):
    def __init__(self):
        board_target = os.environ.get("LEADERBOARD_GRPC", "127.0.0.1:50053")
        account_target = os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")
        self.board = leaderboard_pb2_grpc.LeaderboardStub(grpc.aio.insecure_channel(board_target))
        self.account = account_pb2_grpc.AccountStub(grpc.aio.insecure_channel(account_target))
        self.watchers = defaultdict(set)
        self.queue = None
        self.webhooks = api.WebhookReceiver(api.TokenVerifier(LIVEKIT_KEY, LIVEKIT_SECRET))

    def emit(self, user_id, kind: str, payload: dict) -> None:
        message = event(kind, payload)
        for watcher in list(self.watchers.get(str(user_id), ())):
            watcher.put_nowait(message)

    async def _user(self, conn, user_id):
        return await conn.fetchrow("SELECT id, kind, display_name FROM users WHERE id = $1", user_id)

    async def _names(self, conn, *ids):
        if not ids:
            return {}
        rows = await conn.fetch(
            "SELECT id, display_name FROM users WHERE id = ANY($1::uuid[])",
            [uuid.UUID(str(value)) for value in ids],
        )
        return {str(row["id"]): row["display_name"] for row in rows}

    async def _lock_user(self, conn, user_id) -> None:
        await conn.execute("SELECT pg_advisory_xact_lock($1)", advisory_key(user_id))

    async def _lock_users(self, conn, user_ids) -> None:
        for user_id in sorted(set(user_ids)):
            await self._lock_user(conn, user_id)

    async def Watch(self, request, context):
        user_id = request.user_id
        watcher = asyncio.Queue()
        self.watchers[user_id].add(watcher)
        try:
            yield await self.snapshot(user_id)
            while not context.cancelled():
                yield await watcher.get()
        finally:
            self.watchers[user_id].discard(watcher)
            if not self.watchers[user_id]:
                await self._drop_session(user_id)

    async def _drop_session(self, user_id: str) -> None:
        try:
            uid = uuid.UUID(user_id)
        except ValueError:
            return
        async with db.pool().acquire() as conn:
            await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", uid)
            seat = await self._seat(conn, uid)
        if seat is not None and seat["status"] in ("live", "open"):
            await self._player_left(seat["lobby_id"], uid, "forfeit")

    async def snapshot(self, user_id: str) -> matchup_pb2.GameEvent:
        """The event for where the user is right now, read from Postgres.

        Watch sends this as soon as a client connects, then waits for later events.
        A live seat becomes the play event, an open seat becomes the latest round's
        result, a queue row becomes queued, and anything else is idle.
        """
        try:
            uid = uuid.UUID(user_id)
        except ValueError:
            return event("idle", {})
        async with db.pool().acquire() as conn:
            queued = await conn.fetchval("SELECT 1 FROM queue_entries WHERE user_id = $1", uid)
            seat = await self._seat(conn, uid)
            if seat is not None and seat["status"] == "live":
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", seat["lobby_id"])
                rnd = await conn.fetchrow(
                    "SELECT * FROM rounds WHERE lobby_id = $1 AND status = 'live'",
                    seat["lobby_id"],
                )
                if lobby is not None and rnd is not None:
                    ids = await self._participant_ids(conn, rnd["id"])
                    names = await self._names(conn, *ids)
                    kind, payload = play_payload(lobby, rnd, names, ids)
                    return event(kind, payload)
            if seat is not None and seat["status"] == "open":
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", seat["lobby_id"])
                rnd = await conn.fetchrow(
                    """
                    SELECT * FROM rounds
                    WHERE lobby_id = $1 AND status = 'ended'
                    ORDER BY round_number DESC
                    LIMIT 1
                    """,
                    seat["lobby_id"],
                )
                if lobby is not None and rnd is not None:
                    part = await conn.fetchrow(
                        """
                        SELECT rating_before, rating_after FROM round_participants
                        WHERE round_id = $1 AND user_id = $2
                        """,
                        rnd["id"],
                        uid,
                    )
                    winner = str(rnd["winner_id"]) if rnd["winner_id"] else ""
                    you_kicked = rnd["end_reason"] == "nsfw" and winner != str(uid)
                    before = part["rating_before"] if part else None
                    after = part["rating_after"] if part else None
                    return event(
                        "ended",
                        ended_payload(lobby, rnd, uid, you_kicked, lobby["open_until"], before, after),
                    )
        if queued:
            return event("queued", {})
        return event("idle", {})

    async def GetRound(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
            if rnd is None:
                await context.abort(grpc.StatusCode.NOT_FOUND, "Round not found.")
            allowed = await conn.fetchval(
                "SELECT 1 FROM round_participants WHERE round_id = $1 AND user_id = $2",
                round_id,
                user_id,
            )
            if not allowed:
                await context.abort(grpc.StatusCode.NOT_FOUND, "Round not found.")
            lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", rnd["lobby_id"])
        return matchup_pb2.RoundInfo(
            lobby_id=str(lobby["id"]),
            mode=lobby["kind"],
            status=rnd["status"],
            target=rnd["target_text"] or "",
            round_id=str(rnd["id"]),
            kind=lobby["kind"],
        )

    async def JoinCall(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            lobby = await conn.fetchrow("SELECT status FROM lobbies WHERE id = $1", lobby_id)
            member = await conn.fetchval(
                """
                SELECT 1 FROM lobby_members
                WHERE lobby_id = $1 AND user_id = $2 AND left_at IS NULL
                """,
                lobby_id,
                user_id,
            )
        if lobby is None or not member or lobby["status"] not in ("live", "open"):
            await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
        return matchup_pb2.JoinCredentials(
            url=LIVEKIT_PUBLIC_URL,
            token=self._player_token(user_id, lobby_id),
        )

    async def PublishToUser(self, request, context):
        try:
            payload = json.loads(request.payload_json or "{}")
        except json.JSONDecodeError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "payload_json must be JSON.")
        self.emit(request.user_id, request.type, payload)
        return matchup_pb2.Empty()
