import asyncio
import logging
import uuid

from common import bus, db
from common.game import SOLO_LIMITS, play_payload
from common.gen import round_pb2
from common.livekit import rooms
from common.llm import generator
from common.redis import client
from services.lobby import clients
from services.lobby.lobby import Lobby

_LOCK_TTL = 120
_UNLOCK = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

log = logging.getLogger("find_it_frenzy.lobby")


async def handle(body: dict) -> None:
    kind = body.get("kind")
    try:
        lobby_id = uuid.UUID(str(body.get("lobby_id")))
    except ValueError:
        return
    lobby = await Lobby.find(lobby_id)
    if lobby is None:
        return
    dispatch = {
        "round_create": _round_create,
        "rematch_vote": _rematch_vote,
        "user_joined": _user_joined,
        "user_left": _user_left,
        "nsfw_found": _nsfw_found,
    }.get(kind)
    if dispatch is not None:
        await dispatch(lobby, body)


async def _reject(lobby_id, user_id, detail: str) -> None:
    if user_id:
        await bus.publish_lobby_user(lobby_id, user_id, "error", {"detail": detail})


class _round_lock:
    def __init__(self, lobby_id):
        self.key = f"lobby:{lobby_id}:round"
        self.token = uuid.uuid4().hex

    async def __aenter__(self):
        while not await client().set(self.key, self.token, nx=True, ex=_LOCK_TTL):
            await asyncio.sleep(0.05)
        return self

    async def __aexit__(self, *exc):
        await client().eval(_UNLOCK, 1, self.key, self.token)


async def _round_create(lobby, body: dict) -> None:
    async with _round_lock(lobby.id):
        await _create_round(lobby, body)


async def _create_round(lobby, body: dict) -> None:
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
    if row is None or row["status"] == "closed":
        return
    previous = row["active_round"]
    if previous is not None:
        try:
            await clients.rounds.Resolve(round_pb2.ResolveRequest(round_id=str(previous), reason="superseded"))
        except Exception:
            log.exception("could not supersede %s", previous)
            return
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
        if row is None or row["status"] == "closed":
            return
    payload = body.get("payload") or {}
    difficulty = payload.get("difficulty") or None
    limit = None
    if row["kind"] == "solo":
        difficulty = difficulty or row["difficulty"]
        limit = SOLO_LIMITS.get(difficulty)
        if limit is None:
            log.warning("solo lobby %s has no difficulty", lobby.id)
            return
    else:
        difficulty = None
    try:
        target = await generator().choose_target()
    except Exception:
        log.exception("could not choose a target for %s", lobby.id)
        return
    try:
        created = await clients.rounds.CreateRound(
            round_pb2.CreateRoundRequest(
                lobby_id=str(lobby.id),
                target=target.name,
                target_article=target.article or "",
                limit_seconds=limit or 0,
                difficulty=difficulty or "",
            )
        )
    except Exception:
        log.exception("round create failed for %s", lobby.id)
        return
    round_id = uuid.UUID(created.round_id)
    async with db.pool().acquire() as conn:
        updated = await conn.fetchrow(
            """
            UPDATE lobbies
            SET active_round = $2, status = 'live', open_until = NULL
            WHERE id = $1 AND status <> 'closed'
              AND (active_round IS NULL OR active_round = $3)
            RETURNING *
            """,
            lobby.id,
            round_id,
            previous,
        )
        if updated is None:
            await conn.execute(
                """
                UPDATE rounds
                SET status = 'ended', end_reason = 'superseded', ended_at = now()
                WHERE id = $1 AND status = 'live'
                """,
                round_id,
            )
            return
        await lobby.clear_rematch_votes()
        members = await conn.fetch(
            """
            SELECT m.user_id, u.display_name
            FROM lobby_members m
            LEFT JOIN users u ON u.id = m.user_id
            WHERE m.lobby_id = $1
            ORDER BY m.user_id
            """,
            lobby.id,
        )
        rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
    await bus.publish_lobby(lobby.id, "round", play_payload(updated, rnd, members))
    await bus.publish_game("round_created", lobby.id, round_id=round_id)
    log.info("lobby %s round %s", lobby.id, round_id)


async def _rematch_vote(lobby, body: dict) -> None:
    user_raw = body.get("user_id")
    try:
        user_id = uuid.UUID(user_raw)
    except (TypeError, ValueError):
        return
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
    if row is None or row["status"] == "closed":
        await _reject(lobby.id, user_id, "Lobby not found.")
        return
    lobby.row = row
    if row["active_round"] is not None:
        await _reject(lobby.id, user_id, "A round is already running.")
        return
    if not await lobby.is_member(user_id):
        await _reject(lobby.id, user_id, "You are not in that lobby.")
        return
    if str(user_id) not in await lobby.participants():
        await _reject(lobby.id, user_id, "You are not in the call.")
        return
    difficulty = (body.get("payload") or {}).get("difficulty") or None
    if row["kind"] == "solo" and difficulty and difficulty not in SOLO_LIMITS:
        await _reject(lobby.id, user_id, "Unknown difficulty.")
        return
    await lobby.add_rematch_vote(user_id, difficulty)
    await lobby.check_rematch(user_id, difficulty)


async def _user_joined(lobby, body: dict) -> None:
    try:
        user_id = uuid.UUID(body.get("user_id"))
    except (TypeError, ValueError):
        return
    if not await lobby.is_member(user_id):
        return
    await lobby.participant_joined(user_id)
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
    if row is None or row["status"] != "live" or row["active_round"] is not None:
        return
    lobby.row = row
    present = await lobby.member_ids() & await lobby.participants()
    if row["kind"] == "solo" and present:
        await bus.publish_game("round_create", lobby.id, payload={"difficulty": row["difficulty"] or ""})
    elif row["kind"] in ("duel", "open") and len(present) >= 2:
        await bus.publish_game("round_create", lobby.id)


async def _user_left(lobby, body: dict) -> None:
    try:
        user_id = uuid.UUID(body.get("user_id"))
    except (TypeError, ValueError):
        return
    await lobby.participant_left(user_id)
    await lobby.discard_rematch_votes(user_id)
    if lobby.row["kind"] == "open":
        # Nobody holds a seat in an open lobby once they leave. The link lets them back in.
        await lobby.remove_member(user_id)
    present = await lobby.participants()
    if not present:
        async with db.pool().acquire() as conn:
            await conn.execute(
                """
                UPDATE lobbies
                SET status = 'closed', closed_at = now(), open_until = NULL
                WHERE id = $1 AND status <> 'closed'
                """,
                lobby.id,
            )
        await lobby.clear_participants()
        await lobby.clear_rematch_votes()
        await rooms.delete(lobby.id)
        await bus.publish_lobby(lobby.id, "closed", {"game_id": str(lobby.id)})
        return
    await bus.publish_lobby(
        lobby.id,
        "opponent_left",
        {"game_id": str(lobby.id), "user_id": str(user_id)},
    )
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
    if row is None or row["active_round"] is not None:
        return
    lobby.row = row
    if await lobby.rematch_votes():
        await lobby.check_rematch(None)


async def _nsfw_found(lobby, body: dict) -> None:
    try:
        user_id = uuid.UUID(body.get("user_id"))
    except (TypeError, ValueError):
        return
    async with db.pool().acquire() as conn:
        await conn.execute(
            "DELETE FROM lobby_members WHERE lobby_id = $1 AND user_id = $2",
            lobby.id,
            user_id,
        )
    await rooms.remove(lobby.id, str(user_id))


async def sweep() -> None:
    while True:
        await asyncio.sleep(1)
        try:
            async with db.pool().acquire() as conn:
                closed = await conn.fetch(
                    """
                    UPDATE lobbies
                    SET status = 'closed', closed_at = now(), open_until = NULL
                    WHERE status = 'idle' AND open_until IS NOT NULL AND open_until < now()
                    RETURNING id
                    """
                )
            for row in closed:
                lobby = await Lobby.find(row["id"])
                if lobby is not None:
                    await lobby.clear_participants()
                    await lobby.clear_rematch_votes()
                await rooms.delete(row["id"])
                await bus.publish_lobby(row["id"], "closed", {"game_id": str(row["id"])})
        except Exception:
            log.exception("could not close idle lobbies")

