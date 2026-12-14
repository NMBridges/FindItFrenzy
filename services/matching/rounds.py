import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timezone

import grpc

from hh import db
from hh.gen import account_pb2, leaderboard_pb2, matchup_pb2
from hh.llm import choose_target
from services.matching.events import COUNTDOWN_SECONDS, OPEN_ROOM, SOLO_LIMITS, ended_payload, event, play_payload
from services.matching.queue import AlreadyInGame

log = logging.getLogger("find_it_frenzy.matchup")


class RoundMixin:
    async def _seat(self, conn, user_id):
        """The user's current lobby seat, or none."""
        return await conn.fetchrow(
            """
            SELECT s.lobby_id, l.status, l.kind, l.pool
            FROM lobby_seats s
            JOIN lobbies l ON l.id = s.lobby_id
            WHERE s.user_id = $1
            """,
            user_id,
        )

    async def _busy(self, conn, user_id) -> bool:
        """True when the user's seat is in a live lobby."""
        seat = await self._seat(conn, user_id)
        return seat is not None and seat["status"] == "live"

    async def _take_seat(self, conn, user_id, lobby_id) -> bool:
        """Seat the user in this lobby. False when they are already in a live one."""
        seat = await conn.fetchrow("SELECT lobby_id FROM lobby_seats WHERE user_id = $1 FOR UPDATE", user_id)
        if seat is not None:
            if seat["lobby_id"] == lobby_id:
                return True
            status = await conn.fetchval("SELECT status FROM lobbies WHERE id = $1", seat["lobby_id"])
            if status == "live":
                return False
            await conn.execute("DELETE FROM lobby_seats WHERE user_id = $1", user_id)
        await conn.execute(
            "INSERT INTO lobby_seats (user_id, lobby_id) VALUES ($1, $2)",
            user_id,
            lobby_id,
        )
        return True

    async def _ensure_member(self, conn, lobby_id, user_id) -> None:
        """Add the user to the lobby, or clear left_at if they had left."""
        await conn.execute(
            """
            INSERT INTO lobby_members (lobby_id, user_id)
            VALUES ($1, $2)
            ON CONFLICT (lobby_id, user_id) DO UPDATE
            SET left_at = NULL,
                joined_at = CASE WHEN lobby_members.left_at IS NULL THEN lobby_members.joined_at ELSE now() END,
                rematch_vote = CASE WHEN lobby_members.left_at IS NULL THEN lobby_members.rematch_vote ELSE FALSE END
            """,
            lobby_id,
            user_id,
        )

    async def _current_members(self, conn, lobby_id):
        """Members who have not left, oldest join first."""
        return await conn.fetch(
            """
            SELECT user_id FROM lobby_members
            WHERE lobby_id = $1 AND left_at IS NULL
            ORDER BY joined_at, user_id
            """,
            lobby_id,
        )

    async def _depart_open(self, conn, user_id):
        """Leave an open lobby, closing it when nobody remains. None if they are not in one."""
        seat = await self._seat(conn, user_id)
        if seat is None or seat["status"] != "open":
            return None
        lobby_id = seat["lobby_id"]
        members = await self._current_members(conn, lobby_id)
        others = [str(row["user_id"]) for row in members if row["user_id"] != user_id]
        await conn.execute(
            """
            UPDATE lobby_members
            SET left_at = now(), rematch_vote = FALSE
            WHERE lobby_id = $1 AND user_id = $2 AND left_at IS NULL
            """,
            lobby_id,
            user_id,
        )
        await conn.execute("DELETE FROM lobby_seats WHERE user_id = $1", user_id)
        remaining = await conn.fetchval(
            "SELECT count(*) FROM lobby_members WHERE lobby_id = $1 AND left_at IS NULL",
            lobby_id,
        )
        closed = remaining == 0
        if closed:
            await conn.execute(
                """
                UPDATE lobbies
                SET status = 'closed', closed_at = now(), open_until = NULL
                WHERE id = $1
                """,
                lobby_id,
            )
            await conn.execute("DELETE FROM lobby_seats WHERE lobby_id = $1", lobby_id)
        return {"lobby_id": str(lobby_id), "closed": closed, "others": others}

    async def _insert_round(self, conn, lobby_id, member_ids, name: str, article: str, difficulty, limit_seconds):
        """Insert the next live round, seat its participants, and mark the lobby live."""
        number = await conn.fetchval(
            "SELECT COALESCE(MAX(round_number), 0) + 1 FROM rounds WHERE lobby_id = $1",
            lobby_id,
        )
        rnd = await conn.fetchrow(
            """
            INSERT INTO rounds (
                lobby_id, round_number, status, target_text, target_article, difficulty, limit_seconds
            )
            VALUES ($1, $2, 'live', $3, $4, $5, $6)
            RETURNING *
            """,
            lobby_id,
            number,
            name,
            article,
            difficulty,
            limit_seconds,
        )
        for user_id in member_ids:
            await conn.execute(
                "INSERT INTO round_participants (round_id, user_id) VALUES ($1, $2)",
                rnd["id"],
                user_id,
            )
        await conn.execute(
            "UPDATE lobbies SET status = 'live', open_until = NULL WHERE id = $1",
            lobby_id,
        )
        await conn.execute(
            "UPDATE lobby_members SET rematch_vote = FALSE WHERE lobby_id = $1 AND left_at IS NULL",
            lobby_id,
        )
        return rnd

    async def _participant_ids(self, conn, round_id):
        """User ids seated in the round."""
        rows = await conn.fetch(
            "SELECT user_id FROM round_participants WHERE round_id = $1 ORDER BY user_id",
            round_id,
        )
        return [row["user_id"] for row in rows]

    async def _announce(self, lobby_id, round_id) -> None:
        """Send the play event to each participant still in the lobby."""
        async with db.pool().acquire() as conn:
            lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby_id)
            rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
            if lobby is None or rnd is None:
                return
            member_ids = [row["user_id"] for row in await self._current_members(conn, lobby_id)]
            seated = await self._participant_ids(conn, round_id)
            ids = [uid for uid in seated if uid in set(member_ids)] or seated
            names = await self._names(conn, *ids)
        for user_id in ids:
            kind, payload = play_payload(lobby, rnd, names, ids)
            self.emit(user_id, kind, payload)

    async def _open_round(self, conn, lobby_id, member_ids, difficulty, limit_seconds):
        """Choose a target and insert a live round."""
        target = await choose_target()
        return await self._insert_round(
            conn,
            lobby_id,
            member_ids,
            target.name,
            target.article,
            difficulty,
            limit_seconds,
        )

    async def _begin_created_round(self, lobby_id, round_id, *, new_room: bool) -> None:
        """Open the call, announce the round, and record who is already present."""
        if new_room:
            await self.create_room(str(lobby_id))
        else:
            await self._set_metadata(lobby_id, "open")
        await self._announce(lobby_id, round_id)
        present = await self._identities(lobby_id)
        if present:
            await self._note_present(lobby_id, present)

    async def StartSolo(self, request, context):
        """Start a round in the user's open lobby, or create a solo lobby."""
        limit = SOLO_LIMITS.get(request.difficulty)
        if limit is None:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        created = None
        new_room = False
        try:
            async with db.pool().acquire() as conn:
                async with conn.transaction():
                    await self._lock_user(conn, user_id)
                    user = await self._user(conn, user_id)
                    if user is None:
                        await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
                    if await self._busy(conn, user_id):
                        await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
                    seat = await self._seat(conn, user_id)
                    if seat is not None and seat["status"] == "open":
                        lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", seat["lobby_id"])
                        if lobby is None or lobby["status"] != "open":
                            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
                        members = [row["user_id"] for row in await self._current_members(conn, lobby["id"])]
                        rnd = await self._open_round(conn, lobby["id"], members, request.difficulty, limit)
                        created = {"lobby_id": lobby["id"], "round_id": rnd["id"]}
                    else:
                        await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", user_id)
                        lobby = await conn.fetchrow(
                            """
                            INSERT INTO lobbies (kind, pool, status)
                            VALUES ('solo', NULL, 'live')
                            RETURNING *
                            """
                        )
                        await self._ensure_member(conn, lobby["id"], user_id)
                        if not await self._take_seat(conn, user_id, lobby["id"]):
                            raise AlreadyInGame()
                        rnd = await self._open_round(conn, lobby["id"], [user_id], request.difficulty, limit)
                        created = {"lobby_id": lobby["id"], "round_id": rnd["id"]}
                        new_room = True
        except AlreadyInGame:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
        except grpc.aio.AbortError:
            raise
        except Exception:
            log.exception("could not start solo")
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Could not choose an object.")
        if created is None:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Could not choose an object.")
        log.info("round %s in lobby %s", created["round_id"], created["lobby_id"])
        await self._begin_created_round(created["lobby_id"], created["round_id"], new_room=new_room)
        async with db.pool().acquire() as conn:
            lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", created["lobby_id"])
            rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", created["round_id"])
            ids = await self._participant_ids(conn, rnd["id"])
            names = await self._names(conn, *ids)
        kind, payload = play_payload(lobby, rnd, names, ids)
        return event(kind, payload)

    async def VoteRematch(self, request, context):
        """Record a rematch vote. Start the next round once every remaining member has voted."""
        try:
            lobby_id = uuid.UUID(request.game_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        created = None
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                await self._lock_user(conn, user_id)
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", lobby_id)
                if lobby is None or lobby["status"] == "closed":
                    await context.abort(grpc.StatusCode.NOT_FOUND, "Lobby not found.")
                if lobby["kind"] != "duel":
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Rematch is only for duels.")
                if lobby["status"] != "open":
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "A round is already running.")
                member = await conn.fetchrow(
                    """
                    SELECT left_at FROM lobby_members
                    WHERE lobby_id = $1 AND user_id = $2
                    """,
                    lobby_id,
                    user_id,
                )
                if member is None or member["left_at"] is not None:
                    await context.abort(grpc.StatusCode.PERMISSION_DENIED, "You are not in that lobby.")
                await conn.execute(
                    """
                    UPDATE lobby_members SET rematch_vote = TRUE
                    WHERE lobby_id = $1 AND user_id = $2 AND left_at IS NULL
                    """,
                    lobby_id,
                    user_id,
                )
                counts = await conn.fetchrow(
                    """
                    SELECT count(*) FILTER (WHERE left_at IS NULL) AS members,
                           count(*) FILTER (WHERE left_at IS NULL AND rematch_vote) AS votes
                    FROM lobby_members
                    WHERE lobby_id = $1
                    """,
                    lobby_id,
                )
                if counts["members"] >= 2 and counts["votes"] == counts["members"]:
                    members = [row["user_id"] for row in await self._current_members(conn, lobby_id)]
                    try:
                        rnd = await self._open_round(conn, lobby_id, members, None, None)
                    except Exception:
                        log.exception("could not choose a rematch target")
                        await context.abort(grpc.StatusCode.UNAVAILABLE, "Could not choose an object.")
                    created = rnd["id"]
        if created is None:
            return event("rematch", {"game_id": str(lobby_id), "waiting": True})
        log.info("rematch round %s in lobby %s", created, lobby_id)
        await self._begin_created_round(lobby_id, created, new_room=False)
        async with db.pool().acquire() as conn:
            lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby_id)
            rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", created)
            ids = await self._participant_ids(conn, created)
            names = await self._names(conn, *ids)
        kind, payload = play_payload(lobby, rnd, names, ids)
        return event(kind, payload)

    async def _note_present(self, lobby_id: uuid.UUID, identities: set[str]) -> None:
        """Record who has joined. Publish the scan and start the countdown once everyone is present."""
        job = None
        countdown = []
        round_id = None
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", lobby_id)
                if lobby is None or lobby["status"] != "live":
                    return
                rnd = await conn.fetchrow(
                    """
                    SELECT * FROM rounds
                    WHERE lobby_id = $1 AND status = 'live'
                    FOR UPDATE
                    """,
                    lobby_id,
                )
                if rnd is None or rnd["clock_started_at"] is not None:
                    return
                rows = await conn.fetch(
                    """
                    SELECT p.user_id, p.joined_call, m.left_at
                    FROM round_participants p
                    LEFT JOIN lobby_members m
                      ON m.lobby_id = $2 AND m.user_id = p.user_id
                    WHERE p.round_id = $1
                    """,
                    rnd["id"],
                    lobby_id,
                )
                scanner = rnd["scanner_joined"] or self.scanner_identity(lobby_id) in identities
                active = []
                for row in rows:
                    joined = row["joined_call"] or (row["left_at"] is None and str(row["user_id"]) in identities)
                    if row["left_at"] is None and joined and not row["joined_call"]:
                        await conn.execute(
                            """
                            UPDATE round_participants SET joined_call = TRUE
                            WHERE round_id = $1 AND user_id = $2
                            """,
                            rnd["id"],
                            row["user_id"],
                        )
                    if row["left_at"] is None:
                        active.append(joined)
                await conn.execute(
                    "UPDATE rounds SET scanner_joined = $2 WHERE id = $1",
                    rnd["id"],
                    scanner,
                )
                ready = bool(active) and all(active)
                published = rnd["scan_published"]
                if ready and not published:
                    raw = secrets.token_urlsafe(32)
                    digest = hashlib.sha256(raw.encode()).hexdigest()
                    await conn.execute(
                        """
                        UPDATE rounds
                        SET report_secret_hash = $2, scan_published = TRUE
                        WHERE id = $1
                        """,
                        rnd["id"],
                        digest,
                    )
                    published = True
                    players = [str(row["user_id"]) for row in rows if row["left_at"] is None]
                    job = self._scan_job(lobby_id, rnd["id"], players, rnd["target_text"], raw)
                if scanner and ready and published and rnd["countdown_until"] is None:
                    await conn.execute(
                        """
                        UPDATE rounds
                        SET countdown_until = now() + make_interval(secs => $2)
                        WHERE id = $1
                        """,
                        rnd["id"],
                        COUNTDOWN_SECONDS,
                    )
                    countdown = [str(row["user_id"]) for row in rows if row["left_at"] is None]
                    round_id = rnd["id"]
        if job is not None:
            try:
                await self._publish_job(job)
            except Exception:
                log.exception("could not publish scan for %s", lobby_id)
                await self._unpublish(job["round_id"])
                return
        for user_id in countdown:
            self.emit(
                user_id,
                "countdown",
                {"game_id": str(lobby_id), "round_id": str(round_id), "seconds": COUNTDOWN_SECONDS},
            )

    async def _unpublish(self, round_id) -> None:
        """Undo a scan publish that failed before the clock started."""
        async with db.pool().acquire() as conn:
            await conn.execute(
                """
                UPDATE rounds
                SET scan_published = FALSE, report_secret_hash = NULL, countdown_until = NULL
                WHERE id = $1 AND clock_started_at IS NULL
                """,
                round_id,
            )

    async def _clear_countdown(self, lobby_id) -> None:
        """Drop the countdown when the scanner leaves before the clock starts."""
        async with db.pool().acquire() as conn:
            await conn.execute(
                """
                UPDATE rounds
                SET countdown_until = NULL, scanner_joined = FALSE
                WHERE lobby_id = $1 AND status = 'live' AND clock_started_at IS NULL
                """,
                lobby_id,
            )

    async def _reconcile(self) -> None:
        """Re-check who is present in every live lobby."""
        async with db.pool().acquire() as conn:
            rows = await conn.fetch("SELECT id FROM lobbies WHERE status = 'live'")
        for row in rows:
            present = await self._identities(row["id"])
            if present:
                await self._note_present(row["id"], present)

    async def _begin_clock(self, lobby_id) -> None:
        """Start the round clock and tell participants the round has started."""
        async with db.pool().acquire() as conn:
            rnd = await conn.fetchrow(
                """
                UPDATE rounds
                SET clock_started_at = now(),
                    deadline_at = CASE
                        WHEN limit_seconds IS NOT NULL THEN now() + (limit_seconds * interval '1 second')
                        ELSE NULL
                    END
                WHERE lobby_id = $1 AND status = 'live' AND clock_started_at IS NULL
                RETURNING *
                """,
                lobby_id,
            )
            lobby = None
            if rnd is not None:
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1", lobby_id)
                ids = [row["user_id"] for row in await self._current_members(conn, lobby_id)]
                seated = set(await self._participant_ids(conn, rnd["id"]))
                ids = [uid for uid in ids if uid in seated]
                names = await self._names(conn, *ids)
        if rnd is None or lobby is None:
            return
        await self._set_metadata(lobby_id, "live")
        for user_id in ids:
            kind, payload = play_payload(lobby, rnd, names, ids)
            self.emit(user_id, "started", payload)
        log.info("round %s started", rnd["id"])

    async def _start_due_clocks(self) -> None:
        """Start clocks whose countdown has elapsed, or clear them if the scanner is gone."""
        async with db.pool().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT lobby_id FROM rounds
                WHERE status = 'live' AND clock_started_at IS NULL
                  AND scanner_joined AND countdown_until IS NOT NULL AND countdown_until <= now()
                """
            )
        for row in rows:
            present = await self._identities(row["lobby_id"])
            if present is None:
                continue
            if self.scanner_identity(row["lobby_id"]) in present:
                await self._begin_clock(row["lobby_id"])
            else:
                await self._clear_countdown(row["lobby_id"])

    async def StartClock(self, request, context):
        """Start the clock for a lobby."""
        try:
            lobby_id = uuid.UUID(request.game_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        await self._begin_clock(lobby_id)
        return event("started", {"game_id": str(lobby_id)})

    async def end_round(self, round_id, winner_id, reason, frame_key, outline_key, kicked_id=None):
        """End the live round, rate an account duel, and leave the lobby open or closed."""
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1 FOR UPDATE", round_id)
                if rnd is None or rnd["status"] != "live":
                    return None
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", rnd["lobby_id"])
                parts = await conn.fetch(
                    "SELECT * FROM round_participants WHERE round_id = $1 ORDER BY user_id",
                    round_id,
                )
                ratings = {}
                seated = {row["user_id"] for row in parts}
                if (
                    lobby["kind"] == "duel"
                    and lobby["pool"] == "account"
                    and len(parts) == 2
                    and winner_id is not None
                    and winner_id in seated
                ):
                    ordered = [row["user_id"] for row in parts]
                    result = await self.board.ApplyResult(
                        leaderboard_pb2.ApplyResultRequest(
                            match_id=str(round_id),
                            player_a=str(ordered[0]),
                            player_b=str(ordered[1]),
                            winner_id=str(winner_id),
                        )
                    )
                    ratings[ordered[0]] = (result.rating_a_before, result.rating_a_after)
                    ratings[ordered[1]] = (result.rating_b_before, result.rating_b_after)
                    for uid, (before, after) in ratings.items():
                        await conn.execute(
                            """
                            UPDATE round_participants
                            SET rating_before = $3, rating_after = $4
                            WHERE round_id = $1 AND user_id = $2
                            """,
                            round_id,
                            uid,
                            before,
                            after,
                        )
                remaining = await conn.fetchval(
                    "SELECT count(*) FROM lobby_members WHERE lobby_id = $1 AND left_at IS NULL",
                    lobby["id"],
                )
                open_until = None
                status = "open" if remaining else "closed"
                if status == "open":
                    open_until = datetime.now(timezone.utc) + OPEN_ROOM
                updated_round = await conn.fetchrow(
                    """
                    UPDATE rounds
                    SET status = 'ended',
                        winner_id = $2,
                        end_reason = $3,
                        victory_frame_key = $4,
                        victory_outline_key = $5,
                        ended_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    round_id,
                    winner_id,
                    reason,
                    frame_key,
                    outline_key,
                )
                if status == "closed":
                    updated_lobby = await conn.fetchrow(
                        """
                        UPDATE lobbies
                        SET status = 'closed', open_until = NULL, closed_at = now()
                        WHERE id = $1
                        RETURNING *
                        """,
                        lobby["id"],
                    )
                    await conn.execute("DELETE FROM lobby_seats WHERE lobby_id = $1", lobby["id"])
                else:
                    updated_lobby = await conn.fetchrow(
                        """
                        UPDATE lobbies
                        SET status = 'open', open_until = $2, closed_at = NULL
                        WHERE id = $1
                        RETURNING *
                        """,
                        lobby["id"],
                        open_until,
                    )
        for row in parts:
            before, after = ratings.get(row["user_id"], (None, None))
            you_kicked = kicked_id is not None and row["user_id"] == kicked_id
            self.emit(
                row["user_id"],
                "ended",
                ended_payload(updated_lobby, updated_round, row["user_id"], you_kicked, open_until, before, after),
            )
        if updated_lobby["status"] == "closed":
            await self._delete_room(str(updated_lobby["id"]))
        else:
            await self._drop_scanner(updated_lobby["id"])
            await self._set_metadata(updated_lobby["id"], "open")
        return updated_lobby

    async def _live_round_id(self, conn, lobby_id):
        """The live round in this lobby, if any."""
        return await conn.fetchval(
            "SELECT id FROM rounds WHERE lobby_id = $1 AND status = 'live'",
            lobby_id,
        )

    async def _player_left(self, lobby_id, user_id, reason: str = "forfeit") -> bool:
        """Mark the user as left. End the round only when fewer than two members remain."""
        action = None
        winner_id = None
        end_reason = None
        round_id = None
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                lobby = await conn.fetchrow("SELECT * FROM lobbies WHERE id = $1 FOR UPDATE", lobby_id)
                if lobby is None or lobby["status"] == "closed":
                    return False
                member = await conn.fetchrow(
                    "SELECT left_at FROM lobby_members WHERE lobby_id = $1 AND user_id = $2 FOR UPDATE",
                    lobby_id,
                    user_id,
                )
                if member is None or member["left_at"] is not None:
                    return False
                await conn.execute(
                    """
                    UPDATE lobby_members
                    SET left_at = now(), rematch_vote = FALSE
                    WHERE lobby_id = $1 AND user_id = $2
                    """,
                    lobby_id,
                    user_id,
                )
                await conn.execute(
                    "DELETE FROM lobby_seats WHERE user_id = $1 AND lobby_id = $2",
                    user_id,
                    lobby_id,
                )
                remaining_rows = await self._current_members(conn, lobby_id)
                remaining = [row["user_id"] for row in remaining_rows]
                round_id = await self._live_round_id(conn, lobby_id)
                if lobby["status"] == "open":
                    action = "close" if not remaining else "notice"
                elif lobby["status"] == "live" and round_id is not None and len(remaining) < 2:
                    action = "end"
                    winner_id = remaining[0] if len(remaining) == 1 else None
                    if reason == "nsfw":
                        end_reason = "nsfw"
                    elif winner_id is None:
                        end_reason = "abandon"
                    else:
                        end_reason = "forfeit"
                elif lobby["status"] == "live" and round_id is not None:
                    action = "continue"
                else:
                    action = "notice"
                if action == "close":
                    await conn.execute(
                        """
                        UPDATE lobbies
                        SET status = 'closed', closed_at = now(), open_until = NULL
                        WHERE id = $1
                        """,
                        lobby_id,
                    )
                    await conn.execute("DELETE FROM lobby_seats WHERE lobby_id = $1", lobby_id)
        if action == "end":
            kicked = user_id if reason == "nsfw" else None
            updated = await self.end_round(round_id, winner_id, end_reason, None, None, kicked_id=kicked)
            if updated is not None and updated["status"] == "open":
                await self._remove_identity(str(lobby_id), str(user_id))
            return True
        if action == "close":
            await self._delete_room(str(lobby_id))
            return False
        if action == "continue":
            for other in remaining:
                self.emit(other, "opponent_left", {"game_id": str(lobby_id)})
            if reason == "nsfw":
                self.emit(
                    user_id,
                    "ended",
                    {
                        "game_id": str(lobby_id),
                        "round_id": str(round_id),
                        "solo": False,
                        "you_won": False,
                        "you_kicked": True,
                        "end_reason": "nsfw",
                        "outcome": "nsfw",
                        "open_until": None,
                    },
                )
            await self._remove_identity(str(lobby_id), str(user_id))
            present = await self._identities(lobby_id) or set()
            present.discard(str(user_id))
            await self._note_present(lobby_id, present)
            return False
        if action == "notice":
            for other in remaining:
                self.emit(other, "opponent_left", {"game_id": str(lobby_id)})
            await self._remove_identity(str(lobby_id), str(user_id))
        return False

    async def _on_left(self, lobby_id: uuid.UUID, identity: str) -> None:
        """After a short delay, treat a LiveKit disconnect that stuck as the player leaving."""
        import asyncio

        await asyncio.sleep(0.5)
        present = await self._identities(lobby_id)
        if present is None or identity in present:
            return
        if identity.startswith("scanner"):
            await self._clear_countdown(lobby_id)
            return
        try:
            user_id = uuid.UUID(identity)
        except ValueError:
            return
        await self._player_left(lobby_id, user_id, "forfeit")

    async def ReportWin(self, request, context):
        """Accept a scanner win report and end the round."""
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if not request.frame_key or not request.outline_key:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Victory objects are required.")
        async with db.pool().acquire() as conn:
            rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
            seated = False
            if rnd is not None:
                seated = await conn.fetchval(
                    """
                    SELECT 1 FROM round_participants p
                    JOIN lobby_members m ON m.lobby_id = $3 AND m.user_id = p.user_id AND m.left_at IS NULL
                    WHERE p.round_id = $1 AND p.user_id = $2
                    """,
                    round_id,
                    user_id,
                    rnd["lobby_id"],
                )
        if rnd is None or not self._secret_ok(rnd, request.secret) or not seated:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Report was not accepted.")
        if rnd["status"] == "live":
            await self.end_round(round_id, user_id, "win", request.frame_key, request.outline_key)
        return event("ended", {"game_id": str(rnd["lobby_id"]), "round_id": str(round_id), "ended": True})

    async def ReportDisconnect(self, request, context):
        """Treat a reported disconnect as the player leaving."""
        try:
            lobby_id = uuid.UUID(request.game_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        await self._player_left(lobby_id, user_id, "forfeit")
        return event("ended", {"game_id": str(lobby_id)})

    async def ReportNsfw(self, request, context):
        """Record an NSFW violation and remove the player. Ends the round when fewer than two members remain."""
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            rnd = await conn.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
        if rnd is None or not self._secret_ok(rnd, request.secret):
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Report was not accepted.")
        if rnd["status"] != "live":
            return event("ended", {"game_id": str(rnd["lobby_id"]), "ended": True})
        async with db.pool().acquire() as conn:
            seated = await conn.fetchval(
                "SELECT 1 FROM round_participants WHERE round_id = $1 AND user_id = $2",
                round_id,
                user_id,
            )
        if not seated:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Player is not in that round.")
        await self.account.AddViolation(
            account_pb2.AddViolationRequest(user_id=str(user_id), round_id=str(round_id), reason="nsfw")
        )
        ended = await self._player_left(rnd["lobby_id"], user_id, "nsfw")
        return event("ended", {"game_id": str(rnd["lobby_id"]), "round_id": str(round_id), "ended": ended})

    async def expire(self) -> None:
        """Advance due clocks, end timed-out rounds, and close lobbies whose open window has passed."""
        try:
            await self._reconcile()
            await self._start_due_clocks()
        except Exception:
            log.exception("could not advance rooms")
        async with db.pool().acquire() as conn:
            timed = await conn.fetch(
                """
                SELECT id FROM rounds
                WHERE status = 'live' AND deadline_at IS NOT NULL AND deadline_at < now()
                """
            )
        for row in timed:
            await self.end_round(row["id"], None, "timeout", None, None)
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                closed = await conn.fetch(
                    """
                    UPDATE lobbies
                    SET status = 'closed', closed_at = now(), open_until = NULL
                    WHERE status = 'open' AND open_until IS NOT NULL AND open_until < now()
                    RETURNING id
                    """
                )
                members = []
                if closed:
                    ids = [row["id"] for row in closed]
                    members = await conn.fetch(
                        """
                        SELECT lobby_id, user_id FROM lobby_members
                        WHERE lobby_id = ANY($1::uuid[]) AND left_at IS NULL
                        """,
                        ids,
                    )
                    await conn.execute("DELETE FROM lobby_seats WHERE lobby_id = ANY($1::uuid[])", ids)
        for row in closed:
            await self._delete_room(str(row["id"]))
        for member in members:
            self.emit(member["user_id"], "closed", {"game_id": str(member["lobby_id"])})
