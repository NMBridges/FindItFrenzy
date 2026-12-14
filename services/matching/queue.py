import logging
import uuid

import grpc

from hh import db
from hh.llm import choose_target
from services.matching.events import event

log = logging.getLogger("find_it_frenzy.matchup")


class AlreadyInGame(Exception):
    pass


class QueueMixin:
    async def try_pair(self, pool_name: str) -> None:
        created = None
        try:
            async with db.pool().acquire() as conn:
                async with conn.transaction():
                    peek = await conn.fetch(
                        """
                        SELECT user_id FROM queue_entries
                        WHERE pool = $1
                        ORDER BY enqueued_at, user_id
                        LIMIT 2
                        """,
                        pool_name,
                    )
                    if len(peek) < 2:
                        return
                    ids = [row["user_id"] for row in peek]
                    await self._lock_users(conn, ids)
                    rows = await conn.fetch(
                        """
                        SELECT user_id FROM queue_entries
                        WHERE user_id = ANY($1::uuid[])
                        FOR UPDATE
                        """,
                        ids,
                    )
                    if {row["user_id"] for row in rows} != set(ids):
                        return
                    busy = []
                    for user_id in ids:
                        if await self._busy(conn, user_id):
                            busy.append(user_id)
                    if busy:
                        await conn.execute("DELETE FROM queue_entries WHERE user_id = ANY($1::uuid[])", busy)
                        return
                    try:
                        target = await choose_target()
                    except Exception:
                        log.exception("could not choose a target")
                        return
                    await conn.execute("DELETE FROM queue_entries WHERE user_id = ANY($1::uuid[])", ids)
                    lobby = await conn.fetchrow(
                        """
                        INSERT INTO lobbies (kind, pool, status)
                        VALUES ('duel', $1, 'live')
                        RETURNING *
                        """,
                        pool_name,
                    )
                    for user_id in ids:
                        await self._ensure_member(conn, lobby["id"], user_id)
                        if not await self._take_seat(conn, user_id, lobby["id"]):
                            raise AlreadyInGame()
                    created = await self._insert_round(
                        conn, lobby["id"], ids, target.name, target.article, None, None
                    )
                    created = {"lobby": lobby, "round": created, "members": ids}
        except AlreadyInGame:
            log.info("pairing rolled back because a player is already in a game")
            return
        if created is None:
            return
        lobby = created["lobby"]
        log.info("paired lobby %s", lobby["id"])
        await self.create_room(str(lobby["id"]))
        await self._announce(lobby["id"], created["round"]["id"])
        present = await self._identities(lobby["id"])
        if present:
            await self._note_present(lobby["id"], present)

    async def JoinQueue(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        left = None
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                await self._lock_user(conn, user_id)
                user = await self._user(conn, user_id)
                if user is None:
                    await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
                if await self._busy(conn, user_id):
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
                left = await self._depart_open(conn, user_id)
                await conn.execute(
                    """
                    INSERT INTO queue_entries (user_id, pool)
                    VALUES ($1, $2)
                    ON CONFLICT (user_id) DO UPDATE SET enqueued_at = now(), pool = EXCLUDED.pool
                    """,
                    user_id,
                    user["kind"],
                )
                kind = user["kind"]
        await self._finish_depart(left, user_id)
        await self.try_pair(kind)
        return event("queued", {})

    async def LeaveQueue(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", user_id)
        return event("idle", {})
