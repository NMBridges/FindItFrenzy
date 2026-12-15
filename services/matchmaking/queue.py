import logging
import uuid

import grpc

from common import bus, db
from common.gen import lobby_pb2, matchmaking_pb2
from services.matchmaking import clients

log = logging.getLogger("find_it_frenzy.matchmaking")


def queued() -> matchmaking_pb2.GameEvent:
    return matchmaking_pb2.GameEvent(type="queued", payload_json="{}")


def idle() -> matchmaking_pb2.GameEvent:
    return matchmaking_pb2.GameEvent(type="idle", payload_json="{}")


async def _pair() -> None:
    async with db.pool().acquire() as conn:
        peek = await conn.fetch(
            """
            SELECT user_id FROM queue_entries
            ORDER BY enqueued_at, user_id
            LIMIT 2
            """
        )
    if len(peek) < 2:
        return
    ids = [row["user_id"] for row in peek]
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch(
                "SELECT user_id FROM queue_entries WHERE user_id = ANY($1::uuid[]) FOR UPDATE",
                ids,
            )
            if {row["user_id"] for row in rows} != set(ids):
                return
            await conn.execute("DELETE FROM queue_entries WHERE user_id = ANY($1::uuid[])", ids)
    created = await clients.lobby.Create(
        lobby_pb2.CreateRequest(kind="duel", user_ids=[str(user_id) for user_id in ids])
    )
    payload = {"game_id": created.lobby_id, "solo": False}
    for user_id in ids:
        await bus.publish_user(user_id, "ready", payload)
    log.info("paired lobby %s", created.lobby_id)


async def join(context, raw_user_id: str):
    try:
        user_id = uuid.UUID(raw_user_id)
    except ValueError:
        await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT kind FROM users WHERE id = $1", user_id)
        if row is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
        await conn.execute(
            """
            INSERT INTO queue_entries (user_id, pool)
            VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET enqueued_at = now(), pool = EXCLUDED.pool
            """,
            user_id,
            row["kind"],
        )
    # Guests and accounts wait in one queue. The pool column only records who joined.
    await _pair()
    async with db.pool().acquire() as conn:
        still = await conn.fetchval("SELECT 1 FROM queue_entries WHERE user_id = $1", user_id)
    if still:
        await bus.publish_user(user_id, "queued", {})
    return queued()


async def leave(context, raw_user_id: str):
    try:
        user_id = uuid.UUID(raw_user_id)
    except ValueError:
        await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
    async with db.pool().acquire() as conn:
        await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", user_id)
    await bus.publish_user(user_id, "idle", {})
    return idle()
