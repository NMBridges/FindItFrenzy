"""The cell registry, placement, and the directory of which cell runs each lobby.

Cells announce themselves with heartbeats. Placement picks a healthy, active cell in the wanted
region, falling back to any region, and prefers the one with the most room under its lobby cap.
Room is counted from the directory, so lobbies placed since a cell's last heartbeat count too.
"""

import logging
import os
import uuid

from common import cell, db

log = logging.getLogger("find_it_frenzy.matchmaking")

# A cell missing this long gets no new lobbies. Its open lobbies keep running.
HEARTBEAT_STALE = int(os.environ.get("CELL_HEARTBEAT_STALE", "20"))


class NoCell(Exception):
    """No healthy cell has room for another lobby."""


async def heartbeat(conn, beat) -> None:
    await conn.execute(
        """
        INSERT INTO cells (
            cell_id, region, gateway_url, internal_url, status, lobby_cap,
            open_lobbies, participants, scan_backlog, live_rounds, heartbeat_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, now())
        ON CONFLICT (cell_id) DO UPDATE SET
            region = EXCLUDED.region,
            gateway_url = EXCLUDED.gateway_url,
            internal_url = EXCLUDED.internal_url,
            status = EXCLUDED.status,
            lobby_cap = EXCLUDED.lobby_cap,
            open_lobbies = EXCLUDED.open_lobbies,
            participants = EXCLUDED.participants,
            scan_backlog = EXCLUDED.scan_backlog,
            live_rounds = EXCLUDED.live_rounds,
            heartbeat_at = now()
        """,
        beat.cell_id,
        beat.region,
        beat.gateway_url,
        beat.internal_url,
        "draining" if beat.draining else "active",
        max(beat.lobby_cap, 1),
        beat.open_lobbies,
        beat.participants,
        beat.scan_backlog,
        beat.live_rounds,
    )


async def listed(conn) -> list:
    return await conn.fetch(
        """
        SELECT c.*, c.heartbeat_at > now() - $1::int * interval '1 second' AS healthy
        FROM cells c
        ORDER BY c.region, c.cell_id
        """,
        HEARTBEAT_STALE,
    )


async def usable(conn, cell_id: str):
    """The cell when it can still take a lobby, otherwise None."""
    return await conn.fetchrow(
        """
        SELECT * FROM cells
        WHERE cell_id = $1 AND status = 'active'
          AND heartbeat_at > now() - $2::int * interval '1 second'
        """,
        cell_id,
        HEARTBEAT_STALE,
    )


async def place(conn, region: str):
    row = await conn.fetchrow(
        """
        SELECT c.*
        FROM cells c
        CROSS JOIN LATERAL (
            SELECT count(*) AS placed FROM lobby_directory d
            WHERE d.cell_id = c.cell_id AND d.status = 'open'
        ) load
        WHERE c.status = 'active'
          AND c.heartbeat_at > now() - $2::int * interval '1 second'
          AND load.placed < c.lobby_cap
        ORDER BY (c.region = $1) DESC, load.placed::float / c.lobby_cap, c.scan_backlog, c.cell_id
        LIMIT 1
        """,
        region,
        HEARTBEAT_STALE,
    )
    if row is None:
        raise NoCell("no cell can take a lobby")
    if region and row["region"] != region:
        log.warning("no room in %s, placing in %s", region, row["region"])
    return row


async def create_in(cell_row, kind: str, players, difficulty: str | None, key: str) -> uuid.UUID:
    """Asks a cell for a lobby and records it in the directory. Safe to repeat with the same key."""
    created = await cell.to_cell(
        cell_row["internal_url"],
        cell_row["cell_id"],
        "POST",
        "/internal/lobbies",
        {
            "kind": kind,
            "user_ids": [str(user_id) for user_id, _name in players],
            "display_names": [name or "" for _user_id, name in players],
            "difficulty": difficulty or "",
            "idempotency_key": key,
        },
    )
    lobby_id = uuid.UUID(created["lobby_id"])
    async with db.pool().acquire() as conn:
        await conn.execute(
            """
            INSERT INTO lobby_directory (lobby_id, cell_id, kind)
            VALUES ($1, $2, $3)
            ON CONFLICT (lobby_id) DO NOTHING
            """,
            lobby_id,
            cell_row["cell_id"],
            kind,
        )
    return lobby_id


async def locate(conn, lobby_id):
    return await conn.fetchrow(
        """
        SELECT c.*, c.heartbeat_at > now() - $2::int * interval '1 second' AS healthy
        FROM lobby_directory d
        JOIN cells c ON c.cell_id = d.cell_id
        WHERE d.lobby_id = $1 AND d.status = 'open'
        """,
        lobby_id,
        HEARTBEAT_STALE,
    )


async def closed(conn, lobby_id, cell_id: str) -> None:
    await conn.execute(
        """
        UPDATE lobby_directory SET status = 'closed', closed_at = now()
        WHERE lobby_id = $1 AND cell_id = $2 AND status = 'open'
        """,
        lobby_id,
        cell_id,
    )
