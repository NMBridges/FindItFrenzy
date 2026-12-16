import logging

from common import bus, db
from common.game import REMATCH_TTL
from common.redis import client

log = logging.getLogger("find_it_frenzy.lobby")


def _call_key(lobby_id) -> str:
    return f"lobby:{lobby_id}:call"


def _rematch_key(lobby_id) -> str:
    return f"rematch:{lobby_id}"


def _difficulty_key(lobby_id) -> str:
    return f"rematch:{lobby_id}:difficulty"


class Lobby:
    def __init__(self, row):
        self.row = row
        self.id = row["id"]

    @classmethod
    async def create(cls, kind: str, pool: str | None, user_ids, difficulty: str | None):
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                WITH created AS (
                    INSERT INTO lobbies (kind, pool, status)
                    VALUES ($1, $2, 'open')
                    RETURNING *
                ),
                added AS (
                    INSERT INTO lobby_members (lobby_id, user_id)
                    SELECT created.id, member_id
                    FROM created
                    CROSS JOIN unnest($3::uuid[]) AS member_id
                    ON CONFLICT (lobby_id, user_id) DO NOTHING
                )
                SELECT * FROM created
                """,
                kind,
                pool,
                list(user_ids),
            )
        if difficulty:
            # Difficulty belongs to a round. Hold the requested one until the first round is created.
            await client().set(_difficulty_key(row["id"]), difficulty)
        return cls(row)

    @classmethod
    async def find(cls, lobby_id):
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby_id)
        if row is None:
            return None
        return cls(row)

    async def members(self):
        async with db.pool().acquire() as conn:
            return await conn.fetch(
                """
                SELECT m.user_id, u.display_name
                FROM lobby_members m
                LEFT JOIN users u ON u.id = m.user_id
                WHERE m.lobby_id = $1
                ORDER BY m.user_id
                """,
                self.id,
            )

    async def member_ids(self) -> set[str]:
        return {str(row["user_id"]) for row in await self.members()}

    async def is_member(self, user_id) -> bool:
        async with db.pool().acquire() as conn:
            return bool(
                await conn.fetchval(
                    "SELECT 1 FROM lobby_members WHERE lobby_id = $1 AND user_id = $2",
                    self.id,
                    user_id,
                )
            )

    async def add_member(self, user_id, cap: int) -> bool:
        """Adds a member unless the lobby already holds `cap` of them."""
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                # Locking the lobby serializes joins, so two at once cannot both take the last seat.
                await conn.execute("SELECT 1 FROM lobbies WHERE id = $1 FOR UPDATE", self.id)
                count = await conn.fetchval("SELECT count(*) FROM lobby_members WHERE lobby_id = $1", self.id)
                if count >= cap:
                    return False
                await conn.execute(
                    "INSERT INTO lobby_members (lobby_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                    self.id,
                    user_id,
                )
        return True

    async def remove_member(self, user_id) -> None:
        async with db.pool().acquire() as conn:
            await conn.execute(
                "DELETE FROM lobby_members WHERE lobby_id = $1 AND user_id = $2",
                self.id,
                user_id,
            )

    async def participant_joined(self, user_id) -> None:
        await client().sadd(_call_key(self.id), str(user_id))

    async def participant_left(self, user_id) -> None:
        await client().srem(_call_key(self.id), str(user_id))

    async def participants(self) -> set[str]:
        return set(await client().smembers(_call_key(self.id)))

    async def clear_participants(self) -> None:
        await client().delete(_call_key(self.id))

    async def add_rematch_vote(self, user_id, difficulty: str | None) -> None:
        key = _rematch_key(self.id)
        async with client().pipeline() as pipe:
            pipe.sadd(key, str(user_id))
            pipe.expire(key, REMATCH_TTL)
            await pipe.execute()
        if difficulty:
            await client().set(_difficulty_key(self.id), difficulty, ex=REMATCH_TTL)

    async def rematch_votes(self) -> set[str]:
        return set(await client().smembers(_rematch_key(self.id)))

    async def discard_rematch_votes(self, *user_ids) -> None:
        if user_ids:
            await client().srem(_rematch_key(self.id), *(str(user_id) for user_id in user_ids))

    async def clear_rematch_votes(self) -> None:
        await client().delete(_rematch_key(self.id), _difficulty_key(self.id))

    async def voted_difficulty(self) -> str | None:
        return await client().get(_difficulty_key(self.id))

    async def check_rematch(self, voted_by, difficulty: str | None = None) -> None:
        active = await self.member_ids() & await self.participants()
        votes = await self.rematch_votes()
        stale = votes - active
        if stale:
            await self.discard_rematch_votes(*stale)
            votes -= stale
        enough = bool(active) and active <= votes
        if self.row["kind"] in ("duel", "open"):
            enough = enough and len(active) >= 2
        if enough:
            chosen = difficulty or await self.voted_difficulty()
            await self.clear_rematch_votes()
            await bus.publish_game(
                "round_create",
                self.id,
                payload={"difficulty": chosen or ""},
            )
            return
        await bus.publish_lobby(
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
