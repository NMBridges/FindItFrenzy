import asyncio
import logging
import os
import uuid

import grpc

from common import bus, db, outbox
from services.matchmaking import cells
from utils.gen import matchmaking_pb2

log = logging.getLogger("find_it_frenzy.matchmaking")

# A client that reconnects within this long after being matched is sent its match again.
READY_REPLAY_SECONDS = 120
# Players wait this long for someone in their own region before being paired with anyone.
CROSS_REGION_SECONDS = int(os.environ.get("CROSS_REGION_SECONDS", "20"))
PAIR_INTERVAL = 2.0
_PAIR_WINDOW = 200


def queued() -> matchmaking_pb2.GameEvent:
    return matchmaking_pb2.GameEvent(type="queued", payload_json="{}")


def idle() -> matchmaking_pb2.GameEvent:
    return matchmaking_pb2.GameEvent(type="idle", payload_json="{}")


async def create_match(conn, kind: str, players, difficulty: str | None = None, region: str = ""):
    """Records a lobby to make for `players`, (user_id, display_name) pairs, inside the caller's transaction."""
    match_id = await conn.fetchval(
        """
        INSERT INTO lobby_matches (kind, user_ids, display_names, difficulty, region)
        VALUES ($1, $2::uuid[], $3::text[], $4, $5)
        RETURNING id
        """,
        kind,
        [str(user_id) for user_id, _name in players],
        [name or "" for _user_id, name in players],
        difficulty,
        region,
    )
    await conn.execute(
        "UPDATE queue_entries SET match_id = $1, matched_at = now() WHERE user_id = ANY($2::uuid[])",
        match_id,
        [str(user_id) for user_id, _name in players],
    )
    await outbox.add(conn, "lobby_create", {"match_id": str(match_id)})
    return match_id


def ready_payload(match, gateway_url: str) -> dict:
    return {"game_id": str(match["lobby_id"]), "solo": match["kind"] == "solo", "gateway_url": gateway_url}


async def deliver_match(body: dict) -> None:
    """Outbox sender. Creates the match's lobby in a cell, at most once, then tells its players."""
    match_id = uuid.UUID(body["match_id"])
    async with db.pool().acquire() as conn:
        match = await conn.fetchrow("SELECT * FROM lobby_matches WHERE id = $1", match_id)
        if match is None:
            return
        target = None
        if match["lobby_id"] is None:
            # A retry goes back to the same cell, whose idempotency key returns the lobby it already made.
            # Only a cell that stopped taking lobbies is passed over, leaving any lobby it made to expire empty.
            if match["cell_id"]:
                target = await cells.usable(conn, match["cell_id"])
            if target is None:
                target = await cells.place(conn, match["region"])
                await conn.execute("UPDATE lobby_matches SET cell_id = $2 WHERE id = $1", match_id, target["cell_id"])
    if target is not None:
        players = list(zip(match["user_ids"], match["display_names"]))
        lobby_id = await cells.create_in(target, match["kind"], players, match["difficulty"], str(match_id))
        async with db.pool().acquire() as conn:
            match = await conn.fetchrow(
                "UPDATE lobby_matches SET lobby_id = $2, ready_at = now() WHERE id = $1 RETURNING *",
                match_id,
                lobby_id,
            )
        log.info("%s lobby %s ready in %s", match["kind"], lobby_id, target["cell_id"])
    async with db.pool().acquire() as conn:
        gateway_url = await conn.fetchval("SELECT gateway_url FROM cells WHERE cell_id = $1", match["cell_id"])
    for user_id in match["user_ids"]:
        await bus.publish_user(user_id, "ready", ready_payload(match, gateway_url or ""))


def _partner(rows: list, index: int, now) -> int | None:
    """Who the player at `index` pairs with: the longest waiting in their region, or anyone once they have waited."""
    player = rows[index]
    others = [i for i in range(len(rows)) if i != index]
    for i in others:
        other = rows[i]
        if not player["region"] or not other["region"] or other["region"] == player["region"]:
            return i
    if (now - player["enqueued_at"]).total_seconds() >= CROSS_REGION_SECONDS and others:
        return others[0]
    return None


async def pair_once() -> bool:
    """Makes at most one match. True when it made one."""
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            # Skipping locked entries lets two pairings run at once without taking the same player.
            rows = await conn.fetch(
                """
                SELECT q.user_id, q.region, q.enqueued_at, u.display_name, now() AS now
                FROM queue_entries q
                JOIN users u ON u.id = q.user_id
                WHERE q.match_id IS NULL
                ORDER BY q.enqueued_at, q.user_id
                LIMIT $1
                FOR UPDATE OF q SKIP LOCKED
                """,
                _PAIR_WINDOW,
            )
            for index in range(len(rows)):
                other = _partner(rows, index, rows[0]["now"])
                if other is None:
                    continue
                first, second = sorted((index, other))
                players = [(rows[i]["user_id"], rows[i]["display_name"]) for i in (first, second)]
                # The lobby goes where the player who queued first is.
                region = rows[first]["region"] or rows[second]["region"]
                match_id = await create_match(conn, "duel", players, region=region)
                log.info("paired match %s in %s", match_id, region or "any region")
                return True
    return False


async def pair_all() -> None:
    while await pair_once():
        pass


async def pair_loop() -> None:
    """Pairs on a timer too, so a player who has waited long enough meets someone in another region."""
    while True:
        try:
            await pair_all()
        except Exception:
            log.exception("pairing failed")
        await asyncio.sleep(PAIR_INTERVAL)


async def join(context, raw_user_id: str, region: str = ""):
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
            INSERT INTO queue_entries (user_id, pool, region)
            VALUES ($1, $2, $3)
            ON CONFLICT (user_id) DO UPDATE
            SET enqueued_at = now(), pool = EXCLUDED.pool, region = EXCLUDED.region, match_id = NULL, matched_at = NULL
            """,
            user_id,
            row["kind"],
            region,
        )
    # Guests and accounts wait in one queue. The pool column only records who joined.
    await pair_all()
    async with db.pool().acquire() as conn:
        still = await conn.fetchval("SELECT 1 FROM queue_entries WHERE user_id = $1 AND match_id IS NULL", user_id)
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


async def current(user_id) -> list[dict]:
    """What a client that just connected has missed: its match, or that it is still queued."""
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT q.match_id, q.matched_at > now() - $2::int * interval '1 second' AS recent,
                   m.lobby_id, m.kind, c.gateway_url
            FROM queue_entries q
            LEFT JOIN lobby_matches m ON m.id = q.match_id
            LEFT JOIN cells c ON c.cell_id = m.cell_id
            WHERE q.user_id = $1
            """,
            user_id,
            READY_REPLAY_SECONDS,
        )
        if row is None:
            return []
        if row["match_id"] is None:
            return [{"kind": "queued", "payload": {}}]
        if row["lobby_id"] is not None and row["recent"]:
            # A lobby that already closed stays in the match row. Replaying it puts the player
            # back into a game the cell no longer has, on every refresh.
            if await cells.locate(conn, row["lobby_id"]) is not None:
                return [{"kind": "ready", "payload": ready_payload(row, row["gateway_url"] or "")}]
            await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", user_id)
        return []
