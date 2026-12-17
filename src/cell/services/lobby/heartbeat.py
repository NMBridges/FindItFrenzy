"""Tells the global layer this cell is up and how loaded it is, which is what placement reads.

A cell that stops beating gets no new lobbies after HEARTBEAT_STALE seconds on the global side.
Its open lobbies keep running, since players talk to the cell directly.
"""

import asyncio
import logging
import os

from common import broker, bus, cell, db

log = logging.getLogger("find_it_frenzy.lobby")

INTERVAL = float(os.environ.get("CELL_HEARTBEAT_SECONDS", "5"))


async def load() -> dict:
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                (SELECT count(*) FROM lobbies WHERE status = 'open') AS open_lobbies,
                (SELECT count(*) FROM rounds WHERE status <> 'resolved') AS live_rounds,
                (
                    SELECT count(*) FROM lobby_presence p
                    JOIN lobbies l ON l.id = p.lobby_id
                    WHERE l.status = 'open'
                ) AS participants
            """
        )
    return {
        "cell_id": cell.CELL_ID,
        "region": cell.REGION,
        "gateway_url": cell.GATEWAY_URL,
        "internal_url": cell.INTERNAL_URL,
        "lobby_cap": cell.LOBBY_CAP,
        "draining": cell.DRAINING,
        "open_lobbies": row["open_lobbies"],
        "participants": row["participants"],
        "live_rounds": row["live_rounds"],
        "scan_backlog": await bus.queue_depth(broker.SCAN_QUEUE) or 0,
    }


async def run() -> None:
    failing = False
    while True:
        try:
            await cell.to_global("POST", "/internal/cells/heartbeat", await load())
            if failing:
                log.info("heartbeat reaching the global layer again")
            failing = False
        except Exception as exc:
            if not failing:
                log.warning("heartbeat failed: %s", exc)
            failing = True
        await asyncio.sleep(INTERVAL)
