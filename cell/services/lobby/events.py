"""How the lobby changes state and tells anyone about it.

Every change happens in `lobby_tx`, which holds the lobby's advisory lock until commit, so the
lobby processes in a cell take turns on a lobby. Messages leave through the outbox in the same
transaction:
- `emit` appends a numbered event to lobby_events that players see and can replay.
- `notify` sends a player a message that is not worth replaying, such as an error.
- `command` queues an event for the lobby handler, such as round_create.
- `effect` queues a LiveKit or cross-service call, retried until it succeeds.
"""

import json
import uuid
from contextlib import asynccontextmanager

from common import bus, db, outbox

# How many events a fresh watcher is sent at most.
REPLAY_LIMIT = 500


@asynccontextmanager
async def lobby_tx(lobby_id):
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            # Released at commit or rollback, and by Postgres when the connection dies.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))", str(lobby_id))
            yield conn


def _key(lobby_id, user_id) -> str:
    if user_id is None:
        return f"lobby.{lobby_id}"
    return f"lobby.{lobby_id}.user.{user_id}"


async def emit(conn, lobby_id, kind: str, payload: dict, user_id=None) -> int:
    seq = await conn.fetchval(
        "UPDATE lobbies SET event_seq = event_seq + 1 WHERE id = $1 RETURNING event_seq",
        lobby_id,
    )
    await conn.execute(
        """
        INSERT INTO lobby_events (lobby_id, seq, kind, payload, user_id)
        VALUES ($1, $2, $3, $4::jsonb, $5)
        """,
        lobby_id,
        seq,
        kind,
        json.dumps(payload),
        user_id,
    )
    body = bus.game_body(kind, lobby_id, user_id=user_id, payload=payload)
    body["seq"] = seq
    await outbox.add(conn, _key(lobby_id, user_id), body)
    return seq


async def notify(conn, lobby_id, kind: str, payload: dict, user_id=None) -> None:
    await outbox.add(conn, _key(lobby_id, user_id), bus.game_body(kind, lobby_id, user_id=user_id, payload=payload))


async def command(conn, kind: str, lobby_id, round_id=None, user_id=None, payload=None) -> None:
    await outbox.add(conn, f"game.{kind}", bus.game_body(kind, lobby_id, round_id, user_id, payload))


async def effect(conn, kind: str, body: dict) -> None:
    await outbox.add(conn, kind, body)


def _event(row) -> dict:
    return {
        "kind": row["kind"],
        "lobby_id": str(row["lobby_id"]),
        "user_id": str(row["user_id"]) if row["user_id"] else None,
        "payload": json.loads(row["payload"]),
        "seq": row["seq"],
    }


async def replay(lobby_id: uuid.UUID, user_id: uuid.UUID | None, after_seq: int) -> tuple[list[dict], int]:
    """Events the player has not seen, and the lobby's latest sequence number.

    A player who has seen nothing, `after_seq` 0, starts from the current round's first event,
    or from now when no round is running. With no `user_id`, every player's events are included.
    """
    async with db.pool().acquire() as conn:
        last = await conn.fetchval("SELECT event_seq FROM lobbies WHERE id = $1", lobby_id)
        if last is None:
            return [], 0
        if after_seq <= 0 or after_seq > last:
            start = await conn.fetchval(
                """
                SELECT e.seq FROM lobby_events e
                WHERE e.lobby_id = $1 AND e.kind = 'round'
                  AND EXISTS (SELECT 1 FROM rounds r WHERE r.lobby_id = $1 AND r.status <> 'resolved')
                ORDER BY e.seq DESC
                LIMIT 1
                """,
                lobby_id,
            )
            after_seq = start - 1 if start is not None else last
        rows = await conn.fetch(
            """
            SELECT * FROM lobby_events
            WHERE lobby_id = $1 AND seq > $2 AND ($3::uuid IS NULL OR user_id IS NULL OR user_id = $3)
            ORDER BY seq DESC
            LIMIT $4
            """,
            lobby_id,
            after_seq,
            user_id,
            REPLAY_LIMIT,
        )
    return [_event(row) for row in reversed(rows)], last
