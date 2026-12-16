import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from common import bus, db
from common.game import (
    COUNTDOWN_SECONDS,
    DUEL_LIMIT,
    OPEN_DIFFICULTY,
    SOLO_LIMITS,
    deadline,
    iso,
    participants_payload,
    play_payload,
)
from common.gen import account_pb2
from common.livekit import rooms
from common.llm import generator
from common.redis import client
from services.lobby import clients
from services.lobby.lobby import Lobby
from services.lobby.round import (
    Round,
    add_starter,
    on_departure,
    publish_scan,
    record_ratings,
    remember_starters,
    retry_results,
    schedule_event,
    starters,
)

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
    rnd = await _current_round(lobby, body.get("round_id"))
    found = _HANDLERS.get(kind)
    if found is None:
        return
    handler, needs_round = found
    if needs_round and rnd is None:
        return
    await handler(lobby, rnd, body)


async def _current_round(lobby, event_round):
    rnd = await Round.current(lobby.id)
    if rnd is None or (event_round and event_round != str(rnd.id)):
        return None
    return rnd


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


async def _round_create(lobby, rnd, body: dict) -> None:
    async with _round_lock(lobby.id):
        await _create_round(lobby, body)


async def _create_round(lobby, body: dict) -> None:
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
    if row is None or row["status"] == "closed":
        return
    prior = await Round.current(lobby.id)
    if prior is not None:
        try:
            await prior.resolve(None, "superseded")
        except Exception:
            log.exception("could not supersede %s", prior.id)
            return
    payload = body.get("payload") or {}
    difficulty = payload.get("difficulty") or None
    if row["kind"] == "duel":
        difficulty = None
        limit = DUEL_LIMIT
    else:
        difficulty = difficulty or await lobby.voted_difficulty() or await Round.last_difficulty(lobby.id)
        if row["kind"] == "open":
            difficulty = difficulty or OPEN_DIFFICULTY
        limit = SOLO_LIMITS.get(difficulty)
        if limit is None:
            log.warning("%s lobby %s has no difficulty", row["kind"], lobby.id)
            return
    try:
        target = await generator().choose_target()
    except Exception:
        log.exception("could not choose a target for %s", lobby.id)
        return
    try:
        created = await Round.create(lobby.id, target.name, target.article or None, difficulty, limit)
    except Exception:
        log.exception("round create failed for %s", lobby.id)
        return
    round_id = created.id
    async with db.pool().acquire() as conn:
        updated = await conn.fetchrow(
            "UPDATE lobbies SET open_until = NULL WHERE id = $1 AND status = 'open' RETURNING *",
            lobby.id,
        )
        if updated is None:
            # The lobby closed while the target was being chosen.
            await conn.execute(
                """
                UPDATE rounds
                SET status = 'resolved', end_reason = 'superseded', resolved_at = now()
                WHERE id = $1 AND status <> 'resolved'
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
    await bus.publish_lobby(lobby.id, "round", play_payload(updated, created.row, members))
    await bus.publish_game("round_created", lobby.id, round_id=round_id)
    log.info("lobby %s round %s", lobby.id, round_id)


async def _rematch_vote(lobby, rnd, body: dict) -> None:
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
    if await Round.current(lobby.id) is not None:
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


async def _user_joined(lobby, rnd, body: dict) -> None:
    try:
        user_id = uuid.UUID(body.get("user_id"))
    except (TypeError, ValueError):
        return
    if not await lobby.is_member(user_id):
        return
    await lobby.participant_joined(user_id)
    if rnd is not None and rnd.row["status"] == "live":
        # Earlier states take their starters from the call when the round goes live.
        await add_starter(rnd.id, user_id)
    # The scanner reads a player only once they are admitted, so a find always has a starter behind it.
    await rooms.admit(lobby.id, str(user_id))
    await bus.publish_lobby(lobby.id, "participants", participants_payload(lobby.id, await lobby.members()))
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby.id)
        played = await conn.fetchval("SELECT 1 FROM rounds WHERE lobby_id = $1 LIMIT 1", lobby.id)
    # Only the first round starts on its own. Later ones need a rematch vote.
    if row is None or row["status"] != "open" or played:
        return
    lobby.row = row
    present = await lobby.member_ids() & await lobby.participants()
    if row["kind"] == "solo" and present:
        await bus.publish_game("round_create", lobby.id)
    elif row["kind"] in ("duel", "open") and len(present) >= 2:
        await bus.publish_game("round_create", lobby.id)


async def _user_left(lobby, rnd, body: dict) -> None:
    try:
        user_id = uuid.UUID(body.get("user_id"))
    except (TypeError, ValueError):
        return
    if rnd is not None:
        try:
            await on_departure(rnd, lobby, user_id, "abandoned")
        except Exception:
            log.exception("could not record %s leaving round %s", user_id, rnd.id)
    await lobby.participant_left(user_id)
    await lobby.discard_rematch_votes(user_id)
    if lobby.row["kind"] == "open":
        # Nobody holds a seat in an open lobby once they leave. The link lets them back in.
        await lobby.remove_member(user_id)
    if not await lobby.participants():
        await _close_lobby(lobby)
        return
    await bus.publish_lobby(
        lobby.id,
        "opponent_left",
        {"game_id": str(lobby.id), "user_id": str(user_id)},
    )
    if await Round.current(lobby.id) is not None:
        return
    if await lobby.rematch_votes():
        await lobby.check_rematch(None)


async def _room_finished(lobby, rnd, body: dict) -> None:
    # Someone still in the call, or a round still going, is closed by their own leave.
    if rnd is not None or await lobby.participants():
        return
    await _close_lobby(lobby, delete_room=False)


async def _close_lobby(lobby, *, delete_room: bool = True) -> None:
    async with db.pool().acquire() as conn:
        closed = await conn.fetchrow(
            """
            UPDATE lobbies
            SET status = 'closed', closed_at = now(), open_until = NULL
            WHERE id = $1 AND status <> 'closed'
            RETURNING id
            """,
            lobby.id,
        )
    if closed is None:
        return
    await lobby.clear_participants()
    await lobby.clear_rematch_votes()
    if delete_room:
        await rooms.delete(lobby.id)
    await bus.publish_lobby(lobby.id, "closed", {"game_id": str(lobby.id)})


async def _nsfw_found(lobby, rnd, body: dict) -> None:
    try:
        user_id = uuid.UUID(body.get("user_id"))
    except (TypeError, ValueError):
        user_id = None
    if user_id is None:
        return
    if rnd is not None:
        try:
            secret = str((body.get("payload") or {}).get("secret") or "")
            current = await Round.find(rnd.id)
            if current is not None and current.report_ok(user_id, secret, await starters(rnd.id)):
                await clients.account.AddViolation(
                    account_pb2.AddViolationRequest(user_id=str(user_id), round_id=str(rnd.id), reason="nsfw")
                )
                ended = await on_departure(current, lobby, user_id, "kicked")
                if not ended:
                    await bus.publish_lobby_user(
                        lobby.id,
                        user_id,
                        "ended",
                        {
                            "game_id": str(lobby.id),
                            "round_id": str(rnd.id),
                            "you_won": False,
                            "you_kicked": True,
                            "winner_id": None,
                            "end_reason": "kicked",
                            "outcome": "kicked",
                            "kicked_user_id": str(user_id),
                        },
                    )
        except Exception:
            log.exception("could not record %s kicked from round %s", user_id, rnd.id)
    async with db.pool().acquire() as conn:
        await conn.execute(
            "DELETE FROM lobby_members WHERE lobby_id = $1 AND user_id = $2",
            lobby.id,
            user_id,
        )
    await rooms.remove(lobby.id, str(user_id))


async def _round_created(lobby, rnd, body: dict) -> None:
    await publish_scan(rnd.id)


async def _scanner_joined(lobby, rnd, body: dict) -> None:
    row = rnd.row
    if row["status"] != "warming" or not row["scan_published"]:
        return
    await bus.publish_game("countdown_start", row["lobby_id"], round_id=rnd.id)


async def _scanner_left(lobby, rnd, body: dict) -> None:
    if rnd.row["status"] not in ("warming", "counting_down"):
        return
    await publish_scan(rnd.id)


async def _countdown_start(lobby, rnd, body: dict) -> None:
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE rounds
            SET status = 'counting_down', counting_down_at = now()
            WHERE id = $1 AND status = 'warming' AND scan_published
            RETURNING *
            """,
            rnd.id,
        )
    if row is None:
        return
    starts_at = datetime.now(timezone.utc) + timedelta(seconds=COUNTDOWN_SECONDS)
    await bus.publish_lobby(
        row["lobby_id"],
        "countdown_start",
        {"game_id": str(row["lobby_id"]), "round_id": str(rnd.id), "starts_at": iso(starts_at)},
    )
    delay = (starts_at - datetime.now(timezone.utc)).total_seconds()
    schedule_event(row["lobby_id"], max(delay, 0), "round_start", rnd.id)


async def _round_start(lobby, rnd, body: dict) -> None:
    async with db.pool().acquire() as conn:
        updated = await conn.fetchrow(
            """
            UPDATE rounds
            SET status = 'live', live_at = now()
            WHERE id = $1 AND status = 'counting_down'
            RETURNING *
            """,
            rnd.id,
        )
        if updated is None:
            return
        lobby_row = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", updated["lobby_id"])
        members = await conn.fetch(
            """
            SELECT m.user_id, u.display_name
            FROM lobby_members m
            LEFT JOIN users u ON u.id = m.user_id
            WHERE m.lobby_id = $1
            ORDER BY m.user_id
            """,
            updated["lobby_id"],
        )
    present = await lobby.participants()
    seated = {str(row["user_id"]) for row in members}
    await remember_starters(rnd.id, sorted(present & seated))
    await rooms.metadata(updated["lobby_id"], "live")
    await bus.publish_lobby(updated["lobby_id"], "started", play_payload(lobby_row, updated, members))
    ends_at = deadline(updated)
    if ends_at is not None:
        delay = (ends_at - datetime.now(timezone.utc)).total_seconds()
        schedule_event(updated["lobby_id"], delay, "time_ended", rnd.id)
    log.info("round %s started", rnd.id)


async def _object_found(lobby, rnd, body: dict) -> None:
    raw = body.get("user_id")
    try:
        user_id = uuid.UUID(raw) if raw else None
    except ValueError:
        user_id = None
    secret = str((body.get("payload") or {}).get("secret") or "")
    current = await Round.find(rnd.id)
    if current is None or not current.report_ok(user_id, secret, await starters(rnd.id)):
        return
    await current.resolve(user_id, "found")


async def _time_ended(lobby, rnd, body: dict) -> None:
    await rnd.resolve(None, "timeout")


async def _ratings_applied(lobby, rnd, body: dict) -> None:
    # The round is resolved by now, so it arrives with no current round.
    try:
        round_id = uuid.UUID(str(body.get("round_id")))
    except ValueError:
        return
    ratings = (body.get("payload") or {}).get("ratings") or {}
    await record_ratings(round_id, ratings)
    await bus.publish_lobby(
        lobby.id,
        "ratings",
        {"game_id": str(lobby.id), "round_id": str(round_id), "ratings": ratings},
    )


_HANDLERS = {
    "round_create": (_round_create, False),
    "rematch_vote": (_rematch_vote, False),
    "user_joined": (_user_joined, False),
    "user_left": (_user_left, False),
    "room_finished": (_room_finished, False),
    "nsfw_found": (_nsfw_found, False),
    "round_created": (_round_created, True),
    "scanner_joined": (_scanner_joined, True),
    "scanner_left": (_scanner_left, True),
    "countdown_start": (_countdown_start, True),
    "round_start": (_round_start, True),
    "object_found": (_object_found, True),
    "time_ended": (_time_ended, True),
    "ratings_applied": (_ratings_applied, False),
}


async def sweep() -> None:
    while True:
        await asyncio.sleep(1)
        try:
            async with db.pool().acquire() as conn:
                closed = await conn.fetch(
                    """
                    UPDATE lobbies
                    SET status = 'closed', closed_at = now(), open_until = NULL
                    WHERE status = 'open' AND open_until IS NOT NULL AND open_until < now()
                    RETURNING id
                    """
                )
            for row in closed:
                active = await Round.current(row["id"])
                if active is not None:
                    try:
                        await active.resolve(None, "superseded")
                    except Exception:
                        log.exception("could not supersede %s", active.id)
                found = await Lobby.find(row["id"])
                if found is not None:
                    await found.clear_participants()
                    await found.clear_rematch_votes()
                await rooms.delete(row["id"])
                await bus.publish_lobby(row["id"], "closed", {"game_id": str(row["id"])})
        except Exception:
            log.exception("could not close idle lobbies")
        try:
            await retry_results()
        except Exception:
            log.exception("could not retry round results")


async def recover() -> None:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT rounds.*
            FROM rounds
            JOIN lobbies ON lobbies.id = rounds.lobby_id
            WHERE rounds.status <> 'resolved' AND lobbies.status = 'open'
            """
        )
    now = datetime.now(timezone.utc)
    for row in rows:
        if row["status"] == "live":
            ends_at = deadline(row)
            if ends_at is not None:
                schedule_event(row["lobby_id"], (ends_at - now).total_seconds(), "time_ended", row["id"])
            continue
        present = await rooms.identities(row["lobby_id"])
        scanning = bool(present) and rooms.scanner_name(row["lobby_id"]) in present
        if scanning and row["status"] == "counting_down":
            # The timer died with the old process. Finish what is left of the countdown.
            left = COUNTDOWN_SECONDS - (now - row["counting_down_at"]).total_seconds()
            schedule_event(row["lobby_id"], left, "round_start", row["id"])
            continue
        if scanning and row["scan_published"]:
            await bus.publish_game("countdown_start", row["lobby_id"], round_id=row["id"])
            continue
        await publish_scan(row["id"])
