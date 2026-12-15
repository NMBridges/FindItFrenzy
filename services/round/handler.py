import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

import grpc

from common import bus, db
from common.game import COUNTDOWN_SECONDS, iso, play_payload
from common.gen import account_pb2, lobby_pb2
from common.livekit import rooms
from services.round import clients
from services.round.round import (
    Round,
    on_departure,
    publish_scan,
    remember_starters,
    schedule_deadline,
    starters,
)

log = logging.getLogger("find_it_frenzy.round")


async def _lobby(lobby_id):
    try:
        return await clients.lobby.GetLobby(lobby_pb2.LobbyId(lobby_id=str(lobby_id)))
    except grpc.aio.AioRpcError as exc:
        if exc.code() == grpc.StatusCode.NOT_FOUND:
            return None
        raise


async def handle(body: dict) -> None:
    kind = body.get("kind")
    if kind in {"round_create", "rematch_vote", "user_joined"}:
        return
    lobby_id = body.get("lobby_id")
    if not lobby_id:
        return
    info = await _lobby(lobby_id)
    event_round = body.get("round_id")
    if info is None or not info.active_round or (event_round and event_round != info.active_round):
        return
    round_id = uuid.UUID(info.active_round)
    rnd = await Round.find(round_id)
    if rnd is None or rnd.row["status"] != "live":
        return
    dispatch = {
        "round_created": _round_created,
        "scanner_joined": _scanner_joined,
        "scanner_left": _scanner_left,
        "countdown_start": _countdown_start,
        "round_start": _round_start,
        "user_left": _user_left,
        "nsfw_found": _nsfw_found,
        "object_found": _object_found,
        "time_ended": _time_ended,
    }.get(kind)
    if dispatch is not None:
        await dispatch(rnd, body)


async def _round_created(rnd: Round, body: dict) -> None:
    await publish_scan(rnd.id)


async def _scanner_joined(rnd: Round, body: dict) -> None:
    row = rnd.row
    if row["status"] != "live" or row["clock_started_at"] is not None:
        return
    if not row["scan_published"]:
        return
    await bus.publish_game("countdown_start", row["lobby_id"], round_id=rnd.id)


async def _scanner_left(rnd: Round, body: dict) -> None:
    row = rnd.row
    if row["status"] != "live" or row["clock_started_at"] is not None:
        return
    await publish_scan(rnd.id)


async def _countdown_start(rnd: Round, body: dict) -> None:
    row = rnd.row
    if row["status"] != "live" or row["clock_started_at"] is not None or not row["scan_published"]:
        return
    starts_at = datetime.now(timezone.utc) + timedelta(seconds=COUNTDOWN_SECONDS)
    await bus.publish_lobby(
        row["lobby_id"],
        "countdown_start",
        {"game_id": str(row["lobby_id"]), "round_id": str(rnd.id), "starts_at": iso(starts_at)},
    )
    delay = (starts_at - datetime.now(timezone.utc)).total_seconds()
    if delay > 0:
        await asyncio.sleep(delay)
    await bus.publish_game("round_start", row["lobby_id"], round_id=rnd.id)


async def _round_start(rnd: Round, body: dict) -> None:
    async with db.pool().acquire() as conn:
        updated = await conn.fetchrow(
            """
            UPDATE rounds
            SET clock_started_at = now(),
                deadline_at = CASE
                    WHEN limit_seconds IS NOT NULL THEN now() + (limit_seconds * interval '1 second')
                    ELSE NULL
                END
            WHERE id = $1 AND status = 'live' AND clock_started_at IS NULL
            RETURNING *
            """,
            rnd.id,
        )
        if updated is None:
            return
        lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", updated["lobby_id"])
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
    info = await _lobby(updated["lobby_id"])
    present = set(info.participants) if info is not None else set()
    seated = {str(row["user_id"]) for row in members}
    await remember_starters(rnd.id, sorted(present & seated))
    await rooms.metadata(updated["lobby_id"], "live")
    await bus.publish_lobby(updated["lobby_id"], "started", play_payload(lobby, updated, members))
    if updated["deadline_at"] is not None:
        delay = (updated["deadline_at"] - datetime.now(timezone.utc)).total_seconds()
        schedule_deadline(rnd.id, updated["lobby_id"], delay)
    log.info("round %s started", rnd.id)


async def _user_left(rnd: Round, body: dict) -> None:
    raw = body.get("user_id")
    try:
        user_id = uuid.UUID(raw) if raw else None
    except ValueError:
        user_id = None
    await on_departure(rnd, user_id, "abandoned")


async def _nsfw_found(rnd: Round, body: dict) -> None:
    raw = body.get("user_id")
    try:
        user_id = uuid.UUID(raw) if raw else None
    except ValueError:
        user_id = None
    secret = str((body.get("payload") or {}).get("secret") or "")
    current = await Round.find(rnd.id)
    if current is None or not current.report_ok(user_id, secret, await starters(rnd.id)):
        return
    await clients.account.AddViolation(
        account_pb2.AddViolationRequest(user_id=str(user_id), round_id=str(rnd.id), reason="nsfw")
    )
    ended = await on_departure(current, user_id, "kicked")
    if ended:
        return
    await bus.publish_lobby_user(
        rnd.row["lobby_id"],
        user_id,
        "ended",
        {
            "game_id": str(rnd.row["lobby_id"]),
            "round_id": str(rnd.id),
            "you_won": False,
            "you_kicked": True,
            "winner_id": None,
            "end_reason": "kicked",
            "outcome": "kicked",
            "kicked_user_id": str(user_id),
        },
    )


async def _object_found(rnd: Round, body: dict) -> None:
    raw = body.get("user_id")
    try:
        user_id = uuid.UUID(raw) if raw else None
    except ValueError:
        user_id = None
    payload = body.get("payload") or {}
    frame_key = payload.get("frame_key")
    outline_key = payload.get("outline_key")
    if not frame_key or not outline_key:
        return
    current = await Round.find(rnd.id)
    if current is None or not current.report_ok(user_id, str(payload.get("secret") or ""), await starters(rnd.id)):
        return
    await current.resolve(user_id, "found", frame_key, outline_key)


async def _time_ended(rnd: Round, body: dict) -> None:
    await rnd.resolve(None, "timeout")


async def recover() -> None:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT rounds.*
            FROM rounds
            JOIN lobbies ON lobbies.active_round = rounds.id
            WHERE rounds.status = 'live'
            """
        )
    now = datetime.now(timezone.utc)
    for row in rows:
        if row["deadline_at"] is not None and row["clock_started_at"] is not None:
            delay = (row["deadline_at"] - now).total_seconds()
            schedule_deadline(row["id"], row["lobby_id"], delay)
            continue
        if row["clock_started_at"] is not None:
            continue
        if row["scan_published"]:
            present = await rooms.identities(row["lobby_id"])
            if present and rooms.scanner_name(row["lobby_id"]) in present:
                await bus.publish_game("countdown_start", row["lobby_id"], round_id=row["id"])
                continue
        await publish_scan(row["id"])
