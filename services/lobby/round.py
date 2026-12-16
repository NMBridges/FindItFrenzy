import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import uuid

import aio_pika

from common import broker, bus, db
from common.game import ended_payload, iso
from common.gen import leaderboard_pb2, lobby_pb2
from common.livekit import URL, rooms
from common.redis import client
from services.lobby import clients
from services.lobby.lobby import Lobby

log = logging.getLogger("find_it_frenzy.lobby")

# The loop keeps only a weak reference to a task. Hold each sleep until it finishes.
_pending: set[asyncio.Task] = set()


def _starters_key(round_id) -> str:
    return f"round:{round_id}:starters"


class Round:
    def __init__(self, row):
        self.row = row
        self.id = row["id"]

    @classmethod
    async def create(cls, lobby_id, target: str, article: str | None, difficulty: str | None, limit: int | None):
        async with db.pool().acquire() as conn:
            number = await conn.fetchval(
                "SELECT COALESCE(MAX(round_number), 0) + 1 FROM rounds WHERE lobby_id = $1",
                lobby_id,
            )
            row = await conn.fetchrow(
                """
                INSERT INTO rounds (
                    lobby_id, round_number, status, target_text, target_article, difficulty, limit_seconds
                )
                VALUES ($1, $2, 'warming', $3, $4, $5, $6)
                RETURNING *
                """,
                lobby_id,
                number,
                target,
                article,
                difficulty,
                limit,
            )
        return cls(row)

    @classmethod
    async def current(cls, lobby_id):
        """The lobby's unresolved round. There is at most one."""
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM rounds WHERE lobby_id = $1 AND status <> 'resolved'",
                lobby_id,
            )
        if row is None:
            return None
        return cls(row)

    @classmethod
    async def last_difficulty(cls, lobby_id) -> str | None:
        async with db.pool().acquire() as conn:
            return await conn.fetchval(
                "SELECT difficulty FROM rounds WHERE lobby_id = $1 ORDER BY round_number DESC LIMIT 1",
                lobby_id,
            )

    @classmethod
    async def find(cls, round_id):
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
        if row is None:
            return None
        return cls(row)

    async def participated(self, user_id) -> bool:
        async with db.pool().acquire() as conn:
            found = await conn.fetchval(
                "SELECT 1 FROM round_participants WHERE round_id = $1 AND user_id = $2",
                self.id,
                user_id,
            )
        return found is not None

    async def can_view_victory(self, user_id) -> bool:
        if not await self.participated(user_id):
            return False
        if self.row["winner_id"] == user_id:
            return True
        async with db.pool().acquire() as conn:
            status = await conn.fetchval("SELECT status FROM lobbies WHERE id = $1", self.row["lobby_id"])
        return status == "open"

    @classmethod
    async def list_for(cls, user_id, before_id, limit: int, mode: str = ""):
        async with db.pool().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT r.*, l.kind,
                       COALESCE(
                           array_agg(p.user_id ORDER BY p.user_id) FILTER (WHERE p.user_id IS NOT NULL),
                           '{}'
                       ) AS members
                FROM round_participants mine
                JOIN rounds r ON r.id = mine.round_id
                JOIN lobbies l ON l.id = r.lobby_id
                LEFT JOIN round_participants p ON p.round_id = r.id
                WHERE mine.user_id = $1
                  AND ($4 = '' OR l.kind = $4)
                  AND (
                      $2::uuid IS NULL
                      OR (r.warming_at, r.id) < (
                          SELECT c.warming_at, c.id FROM rounds c WHERE c.id = $2
                      )
                  )
                GROUP BY r.id, l.kind
                ORDER BY r.warming_at DESC, r.id DESC
                LIMIT $3
                """,
                user_id,
                before_id,
                limit,
                mode,
            )
        return [_info(row, row["kind"], row["members"] or [], user_id) for row in rows]

    def report_ok(self, user_id, secret: str, starter_ids: set[str]) -> bool:
        if user_id is None or self.row["status"] != "live" or not self.row["report_secret_hash"] or not secret:
            return False
        digest = hashlib.sha256(secret.encode()).hexdigest()
        if not hmac.compare_digest(self.row["report_secret_hash"], digest):
            return False
        return str(user_id) in starter_ids

    async def resolve(self, winner_id, reason: str, kicked_id=None) -> bool:
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                current = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1 FOR UPDATE", self.id)
                if current is None or current["status"] == "resolved":
                    return False
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", current["lobby_id"])
                part_ids = []
                for user_id in sorted(await starters(self.id)):
                    try:
                        part_ids.append(uuid.UUID(user_id))
                    except ValueError:
                        continue
                ratings = {}
                if lobby["kind"] == "duel" and len(part_ids) == 2 and winner_id in part_ids:
                    result = await clients.board.ApplyResult(
                        leaderboard_pb2.ApplyResultRequest(
                            round_id=str(self.id),
                            player_a=str(part_ids[0]),
                            player_b=str(part_ids[1]),
                            winner_id=str(winner_id),
                            mode="duel",
                        )
                    )
                    ratings = {
                        part_ids[0]: (result.rating_a_before, result.rating_a_after),
                        part_ids[1]: (result.rating_b_before, result.rating_b_after),
                    }
                elif (
                    lobby["kind"] == "solo"
                    and len(part_ids) == 1
                    and reason in ("found", "timeout")
                    and current["difficulty"]
                ):
                    await clients.board.ApplyResult(
                        leaderboard_pb2.ApplyResultRequest(
                            round_id=str(self.id),
                            player_a=str(part_ids[0]),
                            winner_id=str(winner_id) if reason == "found" and winner_id else "",
                            mode="solo",
                            difficulty=current["difficulty"],
                        )
                    )
                for user_id in part_ids:
                    before, after = ratings.get(user_id, (None, None))
                    await conn.execute(
                        """
                        INSERT INTO round_participants (round_id, user_id, rating_before, rating_after)
                        VALUES ($1, $2, $3, $4)
                        ON CONFLICT (round_id, user_id) DO UPDATE
                        SET rating_before = EXCLUDED.rating_before, rating_after = EXCLUDED.rating_after
                        """,
                        self.id,
                        user_id,
                        before,
                        after,
                    )
                updated = await conn.fetchrow(
                    """
                    UPDATE rounds
                    SET status = 'resolved', winner_id = $2, end_reason = $3, resolved_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    self.id,
                    winner_id,
                    reason,
                )
                # An open lobby with no round closes on its own unless someone asks for another.
                waiting = await conn.fetchrow(
                    """
                    UPDATE lobbies
                    SET open_until = now() + interval '5 minutes'
                    WHERE id = $1 AND status = 'open'
                    RETURNING *
                    """,
                    lobby["id"],
                )
                lobby = waiting or lobby
        await client().delete(_starters_key(self.id))
        await bus.publish_lobby(
            lobby["id"],
            "ended",
            ended_payload(lobby, updated, lobby["open_until"], ratings, kicked_id),
        )
        if lobby["status"] == "open":
            await rooms.remove(lobby["id"], rooms.scanner_name(lobby["id"]))
            await rooms.metadata(lobby["id"], "idle")
        log.info("round %s ended (%s)", self.id, reason)
        return True


def _info(row, kind: str, members, user_id=None) -> lobby_pb2.RoundInfo:
    return lobby_pb2.RoundInfo(
        round_id=str(row["id"]),
        lobby_id=str(row["lobby_id"]),
        status=row["status"],
        target=row["target_text"] or "",
        kind=kind or "",
        mode=kind or "",
        created_at=iso(row["warming_at"]) or "",
        members=[str(member_id) for member_id in members],
        user_won=user_id is not None and row["winner_id"] == user_id,
    )


async def publish_scan(round_id) -> bool:
    raw = secrets.token_urlsafe(32)
    async with db.pool().acquire() as conn:
        # A countdown that lost its scanner goes back to warming.
        rnd = await conn.fetchrow(
            """
            UPDATE rounds
            SET status = 'warming', counting_down_at = NULL, report_secret_hash = $2, scan_published = TRUE
            WHERE id = $1 AND status IN ('warming', 'counting_down')
            RETURNING *
            """,
            round_id,
            hashlib.sha256(raw.encode()).hexdigest(),
        )
        if rnd is None:
            return False
        members = await conn.fetch("SELECT user_id FROM lobby_members WHERE lobby_id = $1", rnd["lobby_id"])
    lobby_id = rnd["lobby_id"]
    job = {
        "lobby_id": str(lobby_id),
        "round_id": str(round_id),
        "players": [str(row["user_id"]) for row in members],
        "target": rnd["target_text"] or "",
        "url": URL,
        "token": rooms.token(rooms.scanner_name(lobby_id), str(lobby_id), hidden=True, publish=False),
        "secret": raw,
    }
    try:
        connection = await bus.connection()
        channel = await connection.channel()
        try:
            await channel.declare_queue(broker.SCAN_QUEUE, durable=True)
            await channel.default_exchange.publish(
                aio_pika.Message(body=json.dumps(job).encode()),
                routing_key=broker.SCAN_QUEUE,
            )
        finally:
            await channel.close()
    except Exception:
        log.exception("could not publish scan for %s", round_id)
        async with db.pool().acquire() as conn:
            await conn.execute(
                """
                UPDATE rounds
                SET scan_published = FALSE, report_secret_hash = NULL
                WHERE id = $1 AND status = 'warming'
                """,
                round_id,
            )
        return False
    return True


async def remember_starters(round_id, user_ids) -> None:
    key = _starters_key(round_id)
    await client().delete(key)
    if user_ids:
        await client().sadd(key, *user_ids)


async def starters(round_id) -> set[str]:
    return set(await client().smembers(_starters_key(round_id)))


def schedule_event(lobby_id, delay: float, kind: str, round_id=None) -> None:
    task = asyncio.create_task(_later(lobby_id, delay, kind, round_id))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def _later(lobby_id, delay: float, kind: str, round_id) -> None:
    if delay > 0:
        await asyncio.sleep(delay)
    await bus.publish_game(kind, lobby_id, round_id=round_id)


def _winner(remaining: set[str], kind: str):
    if kind in ("duel", "open") and len(remaining) == 1:
        return uuid.UUID(next(iter(remaining)))
    return None


def _continues(remaining: set[str], kind: str) -> bool:
    if kind in ("duel", "open"):
        return len(remaining) >= 2
    elif kind == "solo":
        return len(remaining) >= 1
    return bool(remaining)


async def on_departure(rnd: Round, lobby: Lobby, user_id, reason: str) -> bool:
    present = set(await lobby.participants())
    if user_id is not None:
        present.discard(str(user_id))
    remaining = present & await starters(rnd.id)
    if _continues(remaining, lobby.row["kind"]):
        return False
    kicked = user_id if reason == "kicked" else None
    return await rnd.resolve(_winner(remaining, lobby.row["kind"]), reason, kicked_id=kicked)
