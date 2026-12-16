"""Moves lobbies along from what Postgres and LiveKit say, not from timers in memory.

Every lobby process runs this loop. Any of them can pick up work another left behind when it
crashed, and each change re-checks its condition inside the lobby's transaction, so two processes
acting on the same lobby do it once. It handles:
- a countdown that has run out: the round goes live;
- a live round past its deadline: it ends as a timeout;
- an open lobby past open_until: it closes;
- every CHECK_SECONDS, each open lobby is compared with its LiveKit room. Presence is corrected,
  a round with no scanner gets another one, or is voided after MAX_SCAN_ATTEMPTS, and a lobby
  nobody joined is closed after EMPTY_GRACE_SECONDS.
"""

import asyncio
import logging
import os
import uuid

from common import db
from common.game import COUNTDOWN_SECONDS
from common.livekit import rooms
from services.lobby.events import lobby_tx
from services.lobby.handler import close_lobby, join, leave
from services.lobby.lobby import Lobby
from services.lobby.round import Round, go_live, queue_scan, resolve, start_countdown

log = logging.getLogger("find_it_frenzy.reconciler")

CHECK_SECONDS = int(os.environ.get("LOBBY_CHECK_SECONDS", "15"))
CHECK_BATCH = 50
CHECK_CONCURRENCY = 10
# A scanner can spend this long warming its models before the round asks for another.
SCAN_GRACE_SECONDS = int(os.environ.get("SCAN_GRACE_SECONDS", "60"))
MAX_SCAN_ATTEMPTS = int(os.environ.get("MAX_SCAN_ATTEMPTS", "5"))
EMPTY_GRACE_SECONDS = int(os.environ.get("EMPTY_GRACE_SECONDS", "120"))
TICK_SECONDS = 1.0


async def run() -> None:
    while True:
        try:
            await tick()
        except Exception:
            log.exception("reconcile failed")
        try:
            delay = await _until_next()
        except Exception:
            delay = TICK_SECONDS
        await asyncio.sleep(delay)


async def tick() -> None:
    async with db.pool().acquire() as conn:
        counting = await conn.fetch(
            """
            SELECT id, lobby_id FROM rounds
            WHERE status = 'counting_down' AND counting_down_at <= now() - $1::int * interval '1 second'
            """,
            COUNTDOWN_SECONDS,
        )
        overdue = await conn.fetch(
            """
            SELECT id, lobby_id FROM rounds
            WHERE status = 'live' AND limit_seconds IS NOT NULL
              AND live_at + limit_seconds * interval '1 second' <= now()
            """
        )
        expired = await conn.fetch(
            "SELECT id FROM lobbies WHERE status = 'open' AND open_until IS NOT NULL AND open_until < now()"
        )
    for row in counting:
        await _guard(_go_live(row["lobby_id"], row["id"]), "start round", row["id"])
    for row in overdue:
        await _guard(_time_out(row["lobby_id"], row["id"]), "time out round", row["id"])
    for row in expired:
        await _guard(_expire(row["id"]), "close idle lobby", row["id"])
    await check_lobbies()


async def _guard(work, what: str, subject) -> None:
    try:
        await work
    except Exception:
        log.exception("could not %s %s", what, subject)


async def _go_live(lobby_id, round_id) -> None:
    async with lobby_tx(lobby_id) as conn:
        await go_live(conn, round_id)


async def _time_out(lobby_id, round_id) -> None:
    async with lobby_tx(lobby_id) as conn:
        due = await conn.fetchval(
            """
            SELECT 1 FROM rounds
            WHERE id = $1 AND status = 'live' AND live_at + limit_seconds * interval '1 second' <= now()
            """,
            round_id,
        )
        if due:
            await resolve(conn, round_id, None, "timeout")


async def _expire(lobby_id) -> None:
    async with lobby_tx(lobby_id) as conn:
        row = await conn.fetchrow(
            "SELECT * FROM lobbies WHERE id = $1 AND status = 'open' AND open_until < now()",
            lobby_id,
        )
        if row is not None:
            await close_lobby(conn, Lobby(row))


async def check_lobbies() -> None:
    async with db.pool().acquire() as conn:
        # Claiming moves checked_at forward, so the other lobby processes skip these for a while.
        claimed = await conn.fetch(
            """
            UPDATE lobbies
            SET checked_at = now()
            WHERE id IN (
                SELECT id FROM lobbies
                WHERE status = 'open' AND checked_at < now() - $1::int * interval '1 second'
                ORDER BY checked_at
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id
            """,
            CHECK_SECONDS,
            CHECK_BATCH,
        )
    limit = asyncio.Semaphore(CHECK_CONCURRENCY)

    async def one(lobby_id) -> None:
        async with limit:
            await _guard(check_lobby(lobby_id), "check lobby", lobby_id)

    await asyncio.gather(*(one(row["id"]) for row in claimed))


async def check_lobby(lobby_id) -> None:
    async with db.pool().acquire() as conn:
        seen_at = await conn.fetchval("SELECT now()")
    present = await rooms.identities(lobby_id)
    if present is None:
        return
    scanner = rooms.scanner_name(lobby_id)
    players = {identity for identity in present if identity != scanner}
    async with lobby_tx(lobby_id) as conn:
        lobby = await Lobby.find(lobby_id, conn)
        if lobby is None or not lobby.open:
            return
        # Only presence recorded before LiveKit was asked can be stale. Later joins are newer than the list.
        recorded = await conn.fetch(
            "SELECT user_id, joined_at FROM lobby_presence WHERE lobby_id = $1",
            lobby_id,
        )
        known = {str(row["user_id"]) for row in recorded}
        for row in recorded:
            if str(row["user_id"]) not in players and row["joined_at"] < seen_at:
                log.info("lobby %s lost %s without a webhook", lobby_id, row["user_id"])
                await leave(conn, lobby, row["user_id"])
                if not await lobby.refresh(conn) or not lobby.open:
                    return
        for identity in players - known:
            try:
                user_id = uuid.UUID(identity)
            except ValueError:
                continue
            if not await lobby.is_member(user_id, conn):
                continue
            log.info("lobby %s gained %s without a webhook", lobby_id, user_id)
            await join(conn, lobby, user_id)
        rnd = await Round.current(conn, lobby_id)
        if rnd is not None:
            await _check_scanner(conn, rnd, scanner in present)
            return
        old = await conn.fetchval(
            "SELECT created_at < now() - $2::int * interval '1 second' FROM lobbies WHERE id = $1",
            lobby_id,
            EMPTY_GRACE_SECONDS,
        )
        if old and not players and not await lobby.participants(conn):
            log.info("lobby %s closed with nobody in it", lobby_id)
            await close_lobby(conn, lobby)


async def _check_scanner(conn, rnd: Round, scanning: bool) -> None:
    row = rnd.row
    if scanning:
        # The scanner_joined webhook was lost.
        if row["status"] == "warming" and row["scan_published"]:
            await start_countdown(conn, rnd.id)
        return
    waited = await conn.fetchval(
        "SELECT $1::timestamptz IS NULL OR $1::timestamptz < now() - $2::int * interval '1 second'",
        row["scan_published_at"],
        SCAN_GRACE_SECONDS,
    )
    if not waited:
        return
    if row["scan_attempts"] >= MAX_SCAN_ATTEMPTS:
        log.warning("round %s never got a scanner", rnd.id)
        await resolve(conn, rnd.id, None, "void")
        return
    log.info("round %s has no scanner, sending another", rnd.id)
    await queue_scan(conn, rnd.id)


async def _until_next() -> float:
    """Seconds until the next countdown or deadline is due, at most TICK_SECONDS."""
    async with db.pool().acquire() as conn:
        due = await conn.fetchval(
            """
            SELECT EXTRACT(EPOCH FROM LEAST(
                (SELECT min(counting_down_at) + $1::int * interval '1 second' FROM rounds WHERE status = 'counting_down'),
                (SELECT min(live_at + limit_seconds * interval '1 second') FROM rounds
                 WHERE status = 'live' AND limit_seconds IS NOT NULL)
            ) - now())
            """,
            COUNTDOWN_SECONDS,
        )
    if due is None:
        return TICK_SECONDS
    return min(TICK_SECONDS, max(0.02, float(due)))
