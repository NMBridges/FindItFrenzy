import logging
import uuid

from common.game import (
    DUEL_LIMIT,
    OPEN_DIFFICULTY,
    SOLO_LIMITS,
    participants_payload,
    play_payload,
    victory_payload,
)
from services.lobby.events import effect, emit, lobby_tx
from services.lobby.lobby import Lobby
from services.lobby.round import (
    Round,
    add_starters,
    on_departure,
    queue_scan,
    record_ratings,
    reject,
    resolve,
    start_countdown,
    starters,
)
from utils.livekit import rooms
from utils.llm import generator

log = logging.getLogger("find_it_frenzy.lobby")


def _uuid(raw):
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None


async def handle(body: dict) -> None:
    """Runs one lobby event. Raising sends the event back to be tried again."""
    lobby_id = _uuid(body.get("lobby_id"))
    handler = _HANDLERS.get(body.get("kind"))
    if lobby_id is None or handler is None:
        return
    await handler(lobby_id, body)


def _payload(body: dict) -> dict:
    return body.get("payload") or {}


async def join(conn, lobby: Lobby, user_id) -> None:
    """A member is in the call. Call inside the lobby's transaction."""
    if not await lobby.is_member(user_id, conn):
        return
    # Admitted on every join, since a player who reconnects comes back as a new participant.
    await effect(conn, "livekit.admit", {"room": str(lobby.id), "identity": str(user_id)})
    if not await lobby.participant_joined(conn, user_id):
        return
    rnd = await Round.current(conn, lobby.id)
    if rnd is not None and rnd.row["status"] == "live":
        # Earlier states take their starters from the call when the round goes live.
        await add_starters(conn, rnd.id, [user_id])
    await emit(conn, lobby.id, "participants", participants_payload(lobby.id, await lobby.members(conn)))
    # Only the first round starts on its own. Later ones need a rematch vote.
    if rnd is not None or await lobby.rounds_played(conn):
        return
    present = await lobby.member_ids(conn) & await lobby.participants(conn)
    if lobby.row["kind"] == "solo" and present:
        await lobby.request_round(conn)
    elif lobby.row["kind"] in ("duel", "open") and len(present) >= 2:
        await lobby.request_round(conn)


async def leave(conn, lobby: Lobby, user_id) -> None:
    """A player is out of the call. Call inside the lobby's transaction."""
    if not await lobby.participant_left(conn, user_id):
        return
    rnd = await Round.current(conn, lobby.id)
    if rnd is not None:
        await on_departure(conn, rnd, lobby, user_id, "abandoned")
    await lobby.discard_rematch_votes(conn, user_id)
    if lobby.row["kind"] == "open":
        # Nobody holds a seat in an open lobby once they leave. The link lets them back in.
        await lobby.remove_member(conn, user_id)
    if not await lobby.participants(conn):
        await close_lobby(conn, lobby)
        return
    await emit(conn, lobby.id, "opponent_left", {"game_id": str(lobby.id), "user_id": str(user_id)})
    if await Round.current(conn, lobby.id) is None and await lobby.rematch_votes(conn):
        await lobby.check_rematch(conn, None)


async def close_lobby(conn, lobby: Lobby, *, delete_room: bool = True) -> bool:
    rnd = await Round.current(conn, lobby.id)
    if rnd is not None:
        await resolve(conn, rnd.id, None, "superseded")
    closed = await conn.fetchrow(
        """
        UPDATE lobbies
        SET status = 'closed', closed_at = now(), open_until = NULL
        WHERE id = $1 AND status <> 'closed'
        RETURNING *
        """,
        lobby.id,
    )
    if closed is None:
        return False
    lobby.row = closed
    await lobby.clear_participants(conn)
    await lobby.clear_rematch_votes(conn)
    if delete_room:
        await effect(conn, "livekit.delete", {"room": str(lobby.id)})
    await effect(conn, "lobby_closed", {"lobby_id": str(lobby.id)})
    await emit(conn, lobby.id, "closed", {"game_id": str(lobby.id)})
    log.info("lobby %s closed", lobby.id)
    return True


async def _round_create(lobby_id, body: dict) -> None:
    payload = _payload(body)
    after = payload.get("after")
    lobby = await Lobby.find(lobby_id)
    if lobby is None or not lobby.open:
        return
    # The model is asked outside the lock, so a slow answer holds up nothing else in the lobby.
    target = await generator().choose_target()
    async with lobby_tx(lobby_id) as conn:
        if not await lobby.refresh(conn) or not lobby.open:
            return
        if after is not None and await lobby.rounds_played(conn) != int(after):
            return
        kind = lobby.row["kind"]
        if kind == "duel":
            difficulty = None
            limit = DUEL_LIMIT
        else:
            difficulty = (
                payload.get("difficulty")
                or await lobby.voted_difficulty(conn)
                or await Round.last_difficulty(conn, lobby_id)
            )
            if kind == "open":
                difficulty = difficulty or OPEN_DIFFICULTY
            limit = SOLO_LIMITS.get(difficulty)
            if limit is None:
                log.warning("%s lobby %s has no difficulty", kind, lobby_id)
                return
        prior = await Round.current(conn, lobby_id)
        if prior is not None:
            await resolve(conn, prior.id, None, "superseded")
        created = await Round.create(conn, lobby_id, target.name, target.article or None, difficulty, limit)
        updated = await conn.fetchrow("UPDATE lobbies SET open_until = NULL WHERE id = $1 RETURNING *", lobby_id)
        await lobby.clear_rematch_votes(conn)
        await emit(conn, lobby_id, "round", play_payload(updated, created.row, await lobby.members(conn)))
        await queue_scan(conn, created.id)
    log.info("lobby %s round %s", lobby_id, created.id)


async def _rematch_vote(lobby_id, body: dict) -> None:
    user_id = _uuid(body.get("user_id"))
    if user_id is None:
        return
    difficulty = _payload(body).get("difficulty") or None
    async with lobby_tx(lobby_id) as conn:
        lobby = await Lobby.find(lobby_id, conn)
        if lobby is None or not lobby.open:
            await reject(conn, lobby_id, user_id, "Lobby not found.")
            return
        if await Round.current(conn, lobby_id) is not None:
            await reject(conn, lobby_id, user_id, "A round is already running.")
            return
        if not await lobby.is_member(user_id, conn):
            await reject(conn, lobby_id, user_id, "You are not in that lobby.")
            return
        if str(user_id) not in await lobby.participants(conn):
            await reject(conn, lobby_id, user_id, "You are not in the call.")
            return
        if lobby.row["kind"] == "solo" and difficulty and difficulty not in SOLO_LIMITS:
            await reject(conn, lobby_id, user_id, "Unknown difficulty.")
            return
        await lobby.add_rematch_vote(conn, user_id, difficulty)
        await lobby.check_rematch(conn, user_id, difficulty)


async def _user_joined(lobby_id, body: dict) -> None:
    user_id = _uuid(body.get("user_id"))
    if user_id is None:
        return
    async with lobby_tx(lobby_id) as conn:
        lobby = await Lobby.find(lobby_id, conn)
        if lobby is not None and lobby.open:
            await join(conn, lobby, user_id)


async def _user_left(lobby_id, body: dict) -> None:
    user_id = _uuid(body.get("user_id"))
    if user_id is None:
        return
    # A player who reconnects shows up again before their old connection's leave arrives.
    present = await rooms.identities(lobby_id)
    if present is None:
        raise RuntimeError(f"could not list room {lobby_id}")
    if str(user_id) in present:
        return
    async with lobby_tx(lobby_id) as conn:
        lobby = await Lobby.find(lobby_id, conn)
        if lobby is not None:
            await leave(conn, lobby, user_id)


async def _room_finished(lobby_id, body: dict) -> None:
    async with lobby_tx(lobby_id) as conn:
        lobby = await Lobby.find(lobby_id, conn)
        if lobby is None or not lobby.open:
            return
        # Someone still in the call, or a round still going, is closed by their own leave.
        if await Round.current(conn, lobby_id) is not None or await lobby.participants(conn):
            return
        await close_lobby(conn, lobby, delete_room=False)


async def _nsfw_found(lobby_id, body: dict) -> None:
    user_id = _uuid(body.get("user_id"))
    if user_id is None:
        return
    secret = str(_payload(body).get("secret") or "")
    async with lobby_tx(lobby_id) as conn:
        lobby = await Lobby.find(lobby_id, conn)
        if lobby is None:
            return
        rnd = await Round.current(conn, lobby_id)
        if rnd is not None and str(rnd.id) != str(body.get("round_id")):
            rnd = None
        if rnd is not None and rnd.report_ok(user_id, secret, await starters(conn, rnd.id)):
            await effect(conn, "violation", {"user_id": str(user_id), "round_id": str(rnd.id), "reason": "nsfw"})
            ended = await on_departure(conn, rnd, lobby, user_id, "kicked")
            if not ended:
                await emit(
                    conn,
                    lobby_id,
                    "ended",
                    {
                        "game_id": str(lobby_id),
                        "round_id": str(rnd.id),
                        "you_won": False,
                        "you_kicked": True,
                        "winner_id": None,
                        "end_reason": "kicked",
                        "outcome": "kicked",
                        "kicked_user_id": str(user_id),
                    },
                    user_id=user_id,
                )
        await lobby.remove_member(conn, user_id)
        await effect(conn, "livekit.remove", {"room": str(lobby_id), "identity": str(user_id)})


async def _scanner_joined(lobby_id, body: dict) -> None:
    async with lobby_tx(lobby_id) as conn:
        rnd = await Round.current(conn, lobby_id)
        claimed = str(body.get("round_id") or "")
        if rnd is not None and (not claimed or claimed == str(rnd.id)):
            await start_countdown(conn, rnd.id)


async def _scanner_left(lobby_id, body: dict) -> None:
    present = await rooms.identities(lobby_id)
    if present is None:
        raise RuntimeError(f"could not list room {lobby_id}")
    claimed = str(body.get("round_id") or "")
    async with lobby_tx(lobby_id) as conn:
        rnd = await Round.current(conn, lobby_id)
        if rnd is None or (claimed and claimed != str(rnd.id)):
            return
        if rooms.scanner_name(lobby_id, rnd.id) in present:
            return
        # A live round's job goes back on the queue by itself when its scanner dies.
        if rnd.row["status"] in ("warming", "counting_down"):
            await queue_scan(conn, rnd.id)


async def _object_found(lobby_id, body: dict) -> None:
    user_id = _uuid(body.get("user_id"))
    payload = _payload(body)
    secret = str(payload.get("secret") or "")
    async with lobby_tx(lobby_id) as conn:
        rnd = await Round.current(conn, lobby_id)
        if rnd is None or str(rnd.id) != str(body.get("round_id")):
            return
        if not rnd.report_ok(user_id, secret, await starters(conn, rnd.id)):
            return
        # An older scanner stored the picture before saying the object was found.
        if payload.get("frame_stored"):
            await conn.execute("UPDATE rounds SET has_frame = TRUE WHERE id = $1", rnd.id)
        await resolve(conn, rnd.id, user_id, "found")


async def _victory_stored(lobby_id, body: dict) -> None:
    user_id = _uuid(body.get("user_id"))
    round_id = _uuid(body.get("round_id"))
    secret = str(_payload(body).get("secret") or "")
    if user_id is None or round_id is None:
        return
    async with lobby_tx(lobby_id) as conn:
        row = await conn.fetchrow(
            "SELECT * FROM rounds WHERE id = $1 AND lobby_id = $2 FOR UPDATE",
            round_id,
            lobby_id,
        )
        if row is None:
            return
        rnd = Round(row)
        # The find is published first and may still be queued. Trying again runs after it.
        if rnd.row["status"] != "resolved":
            raise RuntimeError(f"round {round_id} is not over yet")
        if rnd.row["end_reason"] != "found" or rnd.row["winner_id"] != user_id or not rnd.secret_ok(secret):
            return
        if rnd.row["has_frame"]:
            return
        updated = await conn.fetchrow("UPDATE rounds SET has_frame = TRUE WHERE id = $1 RETURNING *", round_id)
        await emit(conn, lobby_id, "victory", victory_payload(updated))
        await effect(conn, "frame_stored", {"round_id": str(round_id)})


async def _ratings_applied(lobby_id, body: dict) -> None:
    round_id = _uuid(body.get("round_id"))
    if round_id is None:
        return
    ratings = _payload(body).get("ratings") or {}
    async with lobby_tx(lobby_id) as conn:
        await record_ratings(conn, round_id, ratings)
        await emit(
            conn,
            lobby_id,
            "ratings",
            {"game_id": str(lobby_id), "round_id": str(round_id), "ratings": ratings},
        )


_HANDLERS = {
    "round_create": _round_create,
    "rematch_vote": _rematch_vote,
    "user_joined": _user_joined,
    "user_left": _user_left,
    "room_finished": _room_finished,
    "nsfw_found": _nsfw_found,
    "scanner_joined": _scanner_joined,
    "scanner_left": _scanner_left,
    "object_found": _object_found,
    "victory_stored": _victory_stored,
    "ratings_applied": _ratings_applied,
}
