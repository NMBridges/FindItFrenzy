import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import timedelta

from common import broker
from common.game import COUNTDOWN_SECONDS, ended_payload, iso, play_payload
from services.lobby.events import effect, emit, notify
from services.lobby.lobby import Lobby
from utils.livekit import URL, rooms

log = logging.getLogger("find_it_frenzy.lobby")

SCAN_ROUTE = f"queue:{broker.SCAN_QUEUE}"
RESULTS_ROUTE = "results"


class Round:
    def __init__(self, row):
        self.row = row
        self.id = row["id"]

    @classmethod
    async def create(cls, conn, lobby_id, target: str, article: str | None, difficulty: str | None, limit: int | None):
        row = await conn.fetchrow(
            """
            INSERT INTO rounds (
                lobby_id, round_number, status, target_text, target_article, difficulty, limit_seconds
            )
            SELECT $1, COALESCE(MAX(round_number), 0) + 1, 'warming', $2, $3, $4, $5
            FROM rounds WHERE lobby_id = $1
            RETURNING *
            """,
            lobby_id,
            target,
            article,
            difficulty,
            limit,
        )
        return cls(row)

    @classmethod
    async def current(cls, conn, lobby_id):
        """The lobby's unresolved round. There is at most one."""
        row = await conn.fetchrow(
            "SELECT * FROM rounds WHERE lobby_id = $1 AND status <> 'resolved' FOR UPDATE",
            lobby_id,
        )
        if row is None:
            return None
        return cls(row)

    @classmethod
    async def last_difficulty(cls, conn, lobby_id) -> str | None:
        return await conn.fetchval(
            "SELECT difficulty FROM rounds WHERE lobby_id = $1 ORDER BY round_number DESC LIMIT 1",
            lobby_id,
        )

    def secret_ok(self, secret: str) -> bool:
        if not self.row["report_secret_hash"] or not secret:
            return False
        digest = hashlib.sha256(secret.encode()).hexdigest()
        return hmac.compare_digest(self.row["report_secret_hash"], digest)

    def report_ok(self, user_id, secret: str, starter_ids: set[str]) -> bool:
        if user_id is None or self.row["status"] != "live" or not self.secret_ok(secret):
            return False
        return str(user_id) in starter_ids


async def starters(conn, round_id) -> set[str]:
    """Players who were in the call when the round went live, or who joined it while live."""
    rows = await conn.fetch("SELECT user_id FROM round_participants WHERE round_id = $1", round_id)
    return {str(row["user_id"]) for row in rows}


async def add_starters(conn, round_id, user_ids) -> None:
    await conn.execute(
        """
        INSERT INTO round_participants (round_id, user_id)
        SELECT $1, user_id FROM unnest($2::uuid[]) AS user_id
        ON CONFLICT (round_id, user_id) DO NOTHING
        """,
        round_id,
        [str(user_id) for user_id in user_ids],
    )


async def resolve(conn, round_id, winner_id, reason: str, kicked_id=None) -> bool:
    """Ends a round. Call inside the lobby's transaction."""
    current = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1 FOR UPDATE", round_id)
    if current is None or current["status"] == "resolved":
        return False
    lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", current["lobby_id"])
    rows = await conn.fetch(
        "SELECT user_id FROM round_participants WHERE round_id = $1 ORDER BY user_id",
        round_id,
    )
    part_ids = [row["user_id"] for row in rows]
    updated = await conn.fetchrow(
        """
        UPDATE rounds
        SET status = 'resolved', winner_id = $2, end_reason = $3, resolved_at = now()
        WHERE id = $1
        RETURNING *
        """,
        round_id,
        winner_id,
        reason,
    )
    # Every round goes to the global history. Only those with a mode change ratings.
    await effect(conn, RESULTS_ROUTE, report(lobby, updated, part_ids))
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
    await emit(conn, lobby["id"], "ended", ended_payload(lobby, updated, lobby["open_until"], kicked_id))
    if lobby["status"] == "open":
        await effect(conn, "livekit.remove", {"room": str(lobby["id"]), "identity": rooms.scanner_name(lobby["id"], round_id)})
        # Scanner identities used to be one per lobby. Kick that one too until those rooms are gone.
        await effect(conn, "livekit.remove", {"room": str(lobby["id"]), "identity": f"scanner-{lobby['id']}"})
        await effect(conn, "livekit.metadata", {"room": str(lobby["id"]), "metadata": "idle"})
    log.info("round %s ended (%s)", round_id, reason)
    return True


def report(lobby, rnd, part_ids) -> dict:
    """What the global layer keeps of a resolved round. `mode` is empty when it counts for no rating."""
    winner_id = rnd["winner_id"]
    reason = rnd["end_reason"]
    mode = ""
    if lobby["kind"] == "duel" and len(part_ids) == 2 and winner_id in part_ids:
        mode = "duel"
    elif lobby["kind"] == "solo" and len(part_ids) == 1 and reason in ("found", "timeout") and rnd["difficulty"]:
        mode = "solo"
    return {
        "round_id": str(rnd["id"]),
        "lobby_id": str(lobby["id"]),
        "kind": lobby["kind"],
        "mode": mode,
        "player_a": str(part_ids[0]) if part_ids else "",
        "player_b": str(part_ids[1]) if mode == "duel" else "",
        "participants": [str(user_id) for user_id in part_ids],
        "winner_id": str(winner_id) if winner_id and (mode != "solo" or reason == "found") else "",
        "difficulty": (rnd["difficulty"] or "") if mode == "solo" else "",
        "round_difficulty": rnd["difficulty"] or "",
        "end_reason": reason or "",
        "target": rnd["target_text"] or "",
        "target_article": rnd["target_article"] or "",
        "has_frame": bool(rnd["has_frame"]),
        "created_at": iso(rnd["warming_at"]),
        "resolved_at": iso(rnd["resolved_at"]),
    }


async def record_ratings(conn, round_id, ratings: dict) -> None:
    for user_id, change in ratings.items():
        await conn.execute(
            """
            UPDATE round_participants
            SET rating_before = $3, rating_after = $4
            WHERE round_id = $1 AND user_id = $2
            """,
            round_id,
            uuid.UUID(user_id),
            change["before"],
            change["after"],
        )


async def queue_scan(conn, round_id) -> bool:
    """Sends a scanner to the round with a fresh report secret.

    A warming or counting round goes back to warming until the scanner is in the room.
    A live round keeps going, for a scanner that dropped out mid-round.
    """
    raw = secrets.token_urlsafe(32)
    rnd = await conn.fetchrow(
        """
        UPDATE rounds
        SET status = CASE WHEN status = 'live' THEN 'live' ELSE 'warming' END,
            counting_down_at = CASE WHEN status = 'live' THEN counting_down_at END,
            report_secret_hash = $2,
            scan_published = TRUE,
            scan_published_at = now(),
            scan_attempts = scan_attempts + 1
        WHERE id = $1 AND status IN ('warming', 'counting_down', 'live')
        RETURNING *
        """,
        round_id,
        hashlib.sha256(raw.encode()).hexdigest(),
    )
    if rnd is None:
        return False
    lobby_id = rnd["lobby_id"]
    await effect(
        conn,
        SCAN_ROUTE,
        {
            "lobby_id": str(lobby_id),
            "round_id": str(round_id),
            "target": rnd["target_text"] or "",
            "url": URL,
            "token": rooms.token(
                rooms.scanner_name(lobby_id, round_id), str(lobby_id), hidden=True, publish=False, publish_data=True
            ),
            "secret": raw,
        },
    )
    return True


async def start_countdown(conn, round_id) -> bool:
    row = await conn.fetchrow(
        """
        UPDATE rounds
        SET status = 'counting_down', counting_down_at = now()
        WHERE id = $1 AND status = 'warming' AND scan_published
        RETURNING *
        """,
        round_id,
    )
    if row is None:
        return False
    starts_at = row["counting_down_at"] + timedelta(seconds=COUNTDOWN_SECONDS)
    await emit(
        conn,
        row["lobby_id"],
        "countdown_start",
        {"game_id": str(row["lobby_id"]), "round_id": str(round_id), "starts_at": iso(starts_at)},
    )
    return True


async def go_live(conn, round_id) -> bool:
    """Starts the clock once the countdown has run out."""
    updated = await conn.fetchrow(
        """
        UPDATE rounds
        SET status = 'live', live_at = now()
        WHERE id = $1 AND status = 'counting_down'
          AND counting_down_at <= now() - $2::int * interval '1 second'
        RETURNING *
        """,
        round_id,
        COUNTDOWN_SECONDS,
    )
    if updated is None:
        return False
    lobby = await Lobby.find(updated["lobby_id"], conn)
    members = await lobby.members(conn)
    seated = {str(row["user_id"]) for row in members}
    await add_starters(conn, round_id, sorted(await lobby.participants(conn) & seated))
    await effect(conn, "livekit.metadata", {"room": str(lobby.id), "metadata": f"live:{round_id}"})
    await emit(conn, lobby.id, "started", play_payload(lobby.row, updated, members))
    log.info("round %s started", round_id)
    return True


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


async def on_departure(conn, rnd: Round, lobby: Lobby, user_id, reason: str) -> bool:
    """Ends the round if too few of its starters are left. Presence must already exclude the player."""
    present = await lobby.participants(conn)
    if user_id is not None:
        present.discard(str(user_id))
    remaining = present & await starters(conn, rnd.id)
    if _continues(remaining, lobby.row["kind"]):
        return False
    kicked = user_id if reason == "kicked" else None
    return await resolve(conn, rnd.id, _winner(remaining, lobby.row["kind"]), reason, kicked_id=kicked)


async def reject(conn, lobby_id, user_id, detail: str) -> None:
    if user_id:
        await notify(conn, lobby_id, "error", {"detail": detail}, user_id=user_id)
