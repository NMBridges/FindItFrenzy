import logging

from common import db
from common.game import REMATCH_TTL
from services.lobby.events import command, emit

log = logging.getLogger("find_it_frenzy.lobby")


class Lobby:
    def __init__(self, row):
        self.row = row
        self.id = row["id"]

    @classmethod
    async def create(cls, kind: str, pool: str | None, user_ids, difficulty: str | None, names=None, key=None):
        """Makes a lobby, or returns the one an earlier request with the same `key` made."""
        names = list(names or [])
        names += [""] * (len(user_ids) - len(names))
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                WITH created AS (
                    INSERT INTO lobbies (kind, pool, status, requested_difficulty, create_key)
                    VALUES ($1, $2, 'open', $5, $6)
                    ON CONFLICT (create_key) DO NOTHING
                    RETURNING *
                ),
                added AS (
                    INSERT INTO lobby_members (lobby_id, user_id, display_name)
                    SELECT created.id, member.user_id, NULLIF(member.display_name, '')
                    FROM created
                    CROSS JOIN unnest($3::uuid[], $4::text[]) AS member (user_id, display_name)
                    ON CONFLICT (lobby_id, user_id) DO NOTHING
                )
                SELECT * FROM created
                """,
                kind,
                pool,
                list(user_ids),
                names,
                difficulty,
                key,
            )
            if row is None:
                row = await conn.fetchrow("SELECT * FROM lobbies WHERE create_key = $1", key)
        return cls(row)

    @classmethod
    async def find(cls, lobby_id, conn=None):
        if conn is None:
            async with db.pool().acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby_id)
        else:
            row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby_id)
        if row is None:
            return None
        return cls(row)

    async def refresh(self, conn) -> bool:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", self.id)
        if row is None:
            return False
        self.row = row
        return True

    @property
    def open(self) -> bool:
        return self.row["status"] == "open"

    async def members(self, conn):
        return await conn.fetch(
            """
            SELECT user_id, display_name
            FROM lobby_members
            WHERE lobby_id = $1
            ORDER BY user_id
            """,
            self.id,
        )

    async def member_ids(self, conn) -> set[str]:
        return {str(row["user_id"]) for row in await self.members(conn)}

    async def is_member(self, user_id, conn=None) -> bool:
        query = "SELECT 1 FROM lobby_members WHERE lobby_id = $1 AND user_id = $2"
        if conn is None:
            async with db.pool().acquire() as conn:
                return bool(await conn.fetchval(query, self.id, user_id))
        return bool(await conn.fetchval(query, self.id, user_id))

    async def add_member(self, user_id, cap: int, display_name: str = "") -> bool:
        """Adds a member unless the lobby already holds `cap` of them."""
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                # Locking the lobby serializes joins, so two at once cannot both take the last seat.
                await conn.execute("SELECT 1 FROM lobbies WHERE id = $1 FOR UPDATE", self.id)
                count = await conn.fetchval("SELECT count(*) FROM lobby_members WHERE lobby_id = $1", self.id)
                if count >= cap:
                    return False
                await conn.execute(
                    """
                    INSERT INTO lobby_members (lobby_id, user_id, display_name)
                    VALUES ($1, $2, NULLIF($3, ''))
                    ON CONFLICT DO NOTHING
                    """,
                    self.id,
                    user_id,
                    display_name,
                )
        return True

    async def remove_member(self, conn, user_id) -> None:
        await conn.execute("DELETE FROM lobby_members WHERE lobby_id = $1 AND user_id = $2", self.id, user_id)

    async def participant_joined(self, conn, user_id) -> bool:
        """Records a player in the call. False when they already were."""
        added = await conn.fetchval(
            """
            INSERT INTO lobby_presence (lobby_id, user_id) VALUES ($1, $2)
            ON CONFLICT DO NOTHING
            RETURNING 1
            """,
            self.id,
            user_id,
        )
        return bool(added)

    async def participant_left(self, conn, user_id) -> bool:
        removed = await conn.fetchval(
            "DELETE FROM lobby_presence WHERE lobby_id = $1 AND user_id = $2 RETURNING 1",
            self.id,
            user_id,
        )
        return bool(removed)

    async def participants(self, conn) -> set[str]:
        rows = await conn.fetch("SELECT user_id FROM lobby_presence WHERE lobby_id = $1", self.id)
        return {str(row["user_id"]) for row in rows}

    async def clear_participants(self, conn) -> None:
        await conn.execute("DELETE FROM lobby_presence WHERE lobby_id = $1", self.id)

    async def add_rematch_vote(self, conn, user_id, difficulty: str | None) -> None:
        await conn.execute(
            """
            INSERT INTO rematch_votes (lobby_id, user_id, difficulty) VALUES ($1, $2, $3)
            ON CONFLICT (lobby_id, user_id) DO UPDATE
            SET difficulty = EXCLUDED.difficulty, voted_at = now()
            """,
            self.id,
            user_id,
            difficulty,
        )

    async def rematch_votes(self, conn) -> set[str]:
        rows = await conn.fetch(
            """
            SELECT user_id FROM rematch_votes
            WHERE lobby_id = $1 AND voted_at > now() - $2::int * interval '1 second'
            """,
            self.id,
            REMATCH_TTL,
        )
        return {str(row["user_id"]) for row in rows}

    async def discard_rematch_votes(self, conn, *user_ids) -> None:
        if user_ids:
            await conn.execute(
                "DELETE FROM rematch_votes WHERE lobby_id = $1 AND user_id = ANY($2::uuid[])",
                self.id,
                [str(user_id) for user_id in user_ids],
            )

    async def clear_rematch_votes(self, conn) -> None:
        await conn.execute("DELETE FROM rematch_votes WHERE lobby_id = $1", self.id)
        await conn.execute("UPDATE lobbies SET requested_difficulty = NULL WHERE id = $1", self.id)

    async def voted_difficulty(self, conn) -> str | None:
        voted = await conn.fetchval(
            """
            SELECT difficulty FROM rematch_votes
            WHERE lobby_id = $1 AND difficulty IS NOT NULL
              AND voted_at > now() - $2::int * interval '1 second'
            ORDER BY voted_at DESC
            LIMIT 1
            """,
            self.id,
            REMATCH_TTL,
        )
        return voted or await conn.fetchval("SELECT requested_difficulty FROM lobbies WHERE id = $1", self.id)

    async def rounds_played(self, conn) -> int:
        return await conn.fetchval("SELECT COALESCE(MAX(round_number), 0) FROM rounds WHERE lobby_id = $1", self.id)

    async def request_round(self, conn, difficulty: str | None = None) -> None:
        # The handler only acts on the request while round `after` is still the latest, so a
        # request delivered twice creates one round.
        await command(
            conn,
            "round_create",
            self.id,
            payload={"difficulty": difficulty or "", "after": await self.rounds_played(conn)},
        )

    async def check_rematch(self, conn, voted_by, difficulty: str | None = None) -> None:
        active = await self.member_ids(conn) & await self.participants(conn)
        votes = await self.rematch_votes(conn)
        stale = votes - active
        if stale:
            await self.discard_rematch_votes(conn, *stale)
            votes -= stale
        enough = bool(active) and active <= votes
        if self.row["kind"] in ("duel", "open"):
            enough = enough and len(active) >= 2
        if enough:
            chosen = difficulty or await self.voted_difficulty(conn)
            await self.clear_rematch_votes(conn)
            await self.request_round(conn, chosen)
            return
        await emit(
            conn,
            self.id,
            "rematch",
            {
                "game_id": str(self.id),
                "waiting": True,
                "voted_by": str(voted_by) if voted_by else None,
                "voters": sorted(votes),
                "needed": sorted(active),
            },
        )
