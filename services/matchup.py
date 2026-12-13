import asyncio
import json
import logging
import os
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import grpc
import httpx

from hh import db, signing
from hh.llm import choose_target
from hh.gen import account_pb2, account_pb2_grpc, leaderboard_pb2, leaderboard_pb2_grpc, matchup_pb2, matchup_pb2_grpc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.matchup")

SOLO_LIMITS = {
    "impossible": 15,
    "hard": 30,
    "medium": 60,
    "easy": 120,
}
OPEN_ROOM = timedelta(minutes=5)


def _iso(value):
    if value is None:
        return None
    return value.isoformat()


def _event(kind: str, payload: dict) -> matchup_pb2.GameEvent:
    return matchup_pb2.GameEvent(type=kind, payload_json=json.dumps(payload))


def _advisory_key(user_id: uuid.UUID) -> int:
    return user_id.int & 0x7FFFFFFFFFFFFFFF


class AlreadyInGame(Exception):
    pass


class MatchupService(matchup_pb2_grpc.MatchupServicer):
    def __init__(self):
        board_target = os.environ.get("LEADERBOARD_GRPC", "127.0.0.1:50053")
        account_target = os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")
        self.board = leaderboard_pb2_grpc.LeaderboardStub(grpc.aio.insecure_channel(board_target))
        self.account = account_pb2_grpc.AccountStub(grpc.aio.insecure_channel(account_target))
        self.watchers = defaultdict(set)

    def emit(self, user_id, kind: str, payload: dict) -> None:
        event = _event(kind, payload)
        for queue in list(self.watchers.get(str(user_id), ())):
            queue.put_nowait(event)

    async def _user(self, conn, user_id):
        return await conn.fetchrow("SELECT id, kind, display_name FROM users WHERE id = $1", user_id)

    async def _names(self, conn, *ids):
        rows = await conn.fetch(
            "SELECT id, display_name FROM users WHERE id = ANY($1::uuid[])",
            [uuid.UUID(str(value)) for value in ids],
        )
        return {str(row["id"]): row["display_name"] for row in rows}

    async def _node_url(self, conn, node_id):
        if not node_id:
            return ""
        return await conn.fetchval("SELECT base_url FROM media_nodes WHERE id = $1", node_id) or ""

    async def _pick_node(self, conn):
        node = await conn.fetchrow(
            """
            SELECT id, base_url FROM media_nodes
            WHERE last_heartbeat > now() - interval '15 seconds'
            ORDER BY load ASC, id
            LIMIT 1
            """
        )
        if node is None:
            return None
        await conn.execute("UPDATE media_nodes SET load = load + 1 WHERE id = $1", node["id"])
        return node

    async def _release_node(self, conn, node_id):
        if node_id:
            await conn.execute(
                "UPDATE media_nodes SET load = GREATEST(load - 1, 0) WHERE id = $1",
                node_id,
            )

    async def close_media(self, base_url: str, game_id: str, user_id: str = "*") -> None:
        if not base_url:
            return
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                await client.post(
                    f"{base_url.rstrip('/')}/internal/close",
                    json={"game_id": game_id, "user_id": user_id},
                    headers=signing.headers(game_id, user_id),
                )
        except Exception:
            log.exception("could not close media for %s", game_id)

    def _matched_payload(self, row, user_id, names) -> dict:
        mine = str(user_id)
        opponent = str(row["player_b"] if mine == str(row["player_a"]) else row["player_a"])
        return {
            "game_id": str(row["id"]),
            "target": row["target_text"],
            "target_article": row["target_article"],
            "opponent_id": opponent,
            "opponent_name": names.get(opponent, "Opponent"),
            "pool": row["pool"],
            "solo": False,
        }

    def _solo_payload(self, row) -> dict:
        return {
            "game_id": str(row["id"]),
            "target": row["target_text"],
            "target_article": row["target_article"],
            "difficulty": row["difficulty"],
            "limit_seconds": row["limit_seconds"],
            "deadline_at": _iso(row["deadline_at"]),
            "solo": True,
        }

    def _ended_match(self, row, user_id, you_won: bool, you_kicked: bool) -> dict:
        if str(user_id) == str(row["player_a"]):
            before, after = row["rating_a_before"], row["rating_a_after"]
        else:
            before, after = row["rating_b_before"], row["rating_b_after"]
        frame = f"/api/games/{row['id']}/frame" if row["victory_frame_key"] else None
        outline = f"/api/games/{row['id']}/outline" if row["victory_outline_key"] else None
        return {
            "game_id": str(row["id"]),
            "solo": False,
            "winner_id": str(row["winner_id"]) if row["winner_id"] else None,
            "end_reason": row["end_reason"],
            "you_won": you_won,
            "you_kicked": you_kicked,
            "frame_url": frame,
            "outline_url": outline,
            "open_until": _iso(row["open_until"]),
            "rating_before": before,
            "rating_after": after,
            "target": row["target_text"],
            "target_article": row["target_article"],
        }

    def _ended_solo(self, row) -> dict:
        frame = f"/api/games/{row['id']}/frame" if row["victory_frame_key"] else None
        outline = f"/api/games/{row['id']}/outline" if row["victory_outline_key"] else None
        return {
            "game_id": str(row["id"]),
            "solo": True,
            "outcome": row["outcome"],
            "end_reason": row["outcome"],
            "you_won": row["outcome"] == "win",
            "you_kicked": row["outcome"] == "nsfw",
            "frame_url": frame,
            "outline_url": outline,
            "open_until": None,
            "target": row["target_text"],
            "target_article": row["target_article"],
        }

    def _has_left(self, row, user_id) -> bool:
        if str(user_id) == str(row["player_a"]):
            return row["left_a"]
        return row["left_b"]

    async def _lock_user(self, conn, user_id) -> None:
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _advisory_key(user_id))

    async def _lock_users(self, conn, user_ids) -> None:
        for user_id in sorted(set(user_ids)):
            await self._lock_user(conn, user_id)

    async def _busy(self, conn, user_id) -> bool:
        match = await conn.fetchval(
            "SELECT 1 FROM matches WHERE status = 'live' AND (player_a = $1 OR player_b = $1)",
            user_id,
        )
        solo = await conn.fetchval(
            "SELECT 1 FROM solo_runs WHERE status = 'live' AND user_id = $1",
            user_id,
        )
        return bool(match or solo)

    async def _seat_is_live(self, conn, seat) -> bool:
        if seat["mode"] == "solo":
            found = await conn.fetchval(
                "SELECT 1 FROM solo_runs WHERE id = $1 AND status = 'live'",
                seat["game_id"],
            )
        else:
            found = await conn.fetchval(
                "SELECT 1 FROM matches WHERE id = $1 AND status = 'live'",
                seat["game_id"],
            )
        return bool(found)

    async def _claim(self, conn, user_id, game_id, mode: str) -> bool:
        seat = await conn.fetchrow(
            "SELECT game_id, mode FROM active_games WHERE user_id = $1 FOR UPDATE",
            user_id,
        )
        if seat is not None:
            if await self._seat_is_live(conn, seat):
                return False
            await conn.execute("DELETE FROM active_games WHERE user_id = $1", user_id)
        await conn.execute(
            "INSERT INTO active_games (user_id, game_id, mode) VALUES ($1, $2, $3)",
            user_id,
            game_id,
            mode,
        )
        return True

    async def _release(self, conn, game_id) -> None:
        await conn.execute("DELETE FROM active_games WHERE game_id = $1", game_id)

    async def _leave_open(self, conn, user_id):
        row = await conn.fetchrow(
            """
            SELECT * FROM matches
            WHERE status = 'open' AND (player_a = $1 OR player_b = $1)
            ORDER BY started_at DESC
            LIMIT 1
            FOR UPDATE
            """,
            user_id,
        )
        if row is None:
            return None
        left_a = row["left_a"] or row["player_a"] == user_id
        left_b = row["left_b"] or row["player_b"] == user_id
        status = "closed" if left_a and left_b else "open"
        return await conn.fetchrow(
            """
            UPDATE matches
            SET left_a = $2, left_b = $3, status = $4
            WHERE id = $1
            RETURNING *
            """,
            row["id"],
            left_a,
            left_b,
            status,
        )

    async def try_pair(self, pool_name: str) -> None:
        created = None
        names = {}
        try:
            async with db.pool().acquire() as conn:
                async with conn.transaction():
                    peek = await conn.fetch(
                        """
                        SELECT user_id FROM queue_entries
                        WHERE pool = $1
                        ORDER BY enqueued_at, user_id
                        LIMIT 2
                        """,
                        pool_name,
                    )
                    if len(peek) < 2:
                        return
                    ids = [row["user_id"] for row in peek]
                    await self._lock_users(conn, ids)
                    rows = await conn.fetch(
                        """
                        SELECT user_id FROM queue_entries
                        WHERE user_id = ANY($1::uuid[])
                        FOR UPDATE
                        """,
                        ids,
                    )
                    if {row["user_id"] for row in rows} != set(ids):
                        return
                    busy = []
                    for user_id in ids:
                        if await self._busy(conn, user_id):
                            busy.append(user_id)
                    if busy:
                        await conn.execute(
                            "DELETE FROM queue_entries WHERE user_id = ANY($1::uuid[])",
                            busy,
                        )
                        return
                    node = await self._pick_node(conn)
                    if node is None:
                        log.warning("no media node available for %s", pool_name)
                        return
                    try:
                        target = await choose_target()
                    except Exception:
                        log.exception("could not choose a target")
                        await self._release_node(conn, node["id"])
                        return
                    names = await self._names(conn, *ids)
                    await conn.execute("DELETE FROM queue_entries WHERE user_id = ANY($1::uuid[])", ids)
                    created = await conn.fetchrow(
                        """
                        INSERT INTO matches (
                            pool, status, player_a, player_b, target_text, target_article, media_node_id
                        )
                        VALUES ($1, 'live', $2, $3, $4, $5, $6)
                        RETURNING *
                        """,
                        pool_name,
                        ids[0],
                        ids[1],
                        target.name,
                        target.article,
                        node["id"],
                    )
                    for player in ids:
                        if not await self._claim(conn, player, created["id"], "match"):
                            raise AlreadyInGame()
        except AlreadyInGame:
            log.info("pairing rolled back because a player is already in a game")
            return
        if created is None:
            return
        log.info("paired %s", created["id"])
        for player in (created["player_a"], created["player_b"]):
            self.emit(player, "matched", self._matched_payload(created, player, names))

    async def JoinQueue(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        left = None
        base_url = ""
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                await self._lock_user(conn, user_id)
                user = await self._user(conn, user_id)
                if user is None:
                    await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
                if await self._busy(conn, user_id):
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
                left = await self._leave_open(conn, user_id)
                if left is not None:
                    base_url = await self._node_url(conn, left["media_node_id"])
                await conn.execute(
                    """
                    INSERT INTO queue_entries (user_id, pool)
                    VALUES ($1, $2)
                    ON CONFLICT (user_id) DO UPDATE SET enqueued_at = now(), pool = EXCLUDED.pool
                    """,
                    user_id,
                    user["kind"],
                )
                kind = user["kind"]
        if left is not None:
            await self.close_media(base_url, str(left["id"]), str(user_id))
            other = left["player_b"] if left["player_a"] == user_id else left["player_a"]
            if left["status"] == "closed":
                self.emit(other, "closed", {"game_id": str(left["id"])})
            else:
                self.emit(other, "opponent_left", {"game_id": str(left["id"])})
        await self.try_pair(kind)
        return _event("queued", {})

    async def LeaveQueue(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", user_id)
        return _event("idle", {})

    async def StartSolo(self, request, context):
        limit = SOLO_LIMITS.get(request.difficulty)
        if limit is None:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        try:
            target = await choose_target()
        except Exception:
            log.exception("could not choose a solo target")
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Could not choose an object.")
        created = None
        left = None
        left_url = ""
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                await self._lock_user(conn, user_id)
                user = await self._user(conn, user_id)
                if user is None:
                    await context.abort(grpc.StatusCode.NOT_FOUND, "User not found.")
                if await self._busy(conn, user_id):
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
                left = await self._leave_open(conn, user_id)
                if left is not None:
                    left_url = await self._node_url(conn, left["media_node_id"])
                await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", user_id)
                node = await self._pick_node(conn)
                if node is None:
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "No media server is available.")
                created = await conn.fetchrow(
                    """
                    INSERT INTO solo_runs (
                        user_id, difficulty, limit_seconds, target_text, target_article, media_node_id,
                        status, deadline_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, 'live', NULL)
                    RETURNING *
                    """,
                    user_id,
                    request.difficulty,
                    limit,
                    target.name,
                    target.article,
                    node["id"],
                )
                if not await self._claim(conn, user_id, created["id"], "solo"):
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "You are already in a game.")
        if left is not None:
            await self.close_media(left_url, str(left["id"]), str(user_id))
            other = left["player_b"] if left["player_a"] == user_id else left["player_a"]
            if left["status"] == "closed":
                self.emit(other, "closed", {"game_id": str(left["id"])})
            else:
                self.emit(other, "opponent_left", {"game_id": str(left["id"])})
        log.info("solo %s %s", created["id"], request.difficulty)
        payload = self._solo_payload(created)
        self.emit(user_id, "solo", payload)
        return _event("solo", payload)

    async def StartClock(self, request, context):
        try:
            game_id = uuid.UUID(request.game_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            solo = await conn.fetchrow(
                """
                UPDATE solo_runs
                SET deadline_at = now() + (limit_seconds * interval '1 second')
                WHERE id = $1 AND status = 'live' AND deadline_at IS NULL
                RETURNING *
                """,
                game_id,
            )
            if solo is not None:
                payload = self._solo_payload(solo)
                self.emit(solo["user_id"], "started", payload)
                log.info("solo %s clock started", solo["id"])
                return _event("started", payload)
            match = await conn.fetchrow(
                "SELECT * FROM matches WHERE id = $1 AND status = 'live'",
                game_id,
            )
            names = {}
            if match is not None:
                names = await self._names(conn, match["player_a"], match["player_b"])
        if match is None:
            return _event("started", {})
        for player_id in (match["player_a"], match["player_b"]):
            self.emit(player_id, "started", self._matched_payload(match, player_id, names))
        log.info("match %s started", match["id"])
        return _event("started", {})

    async def Watch(self, request, context):
        user_id = request.user_id
        queue = asyncio.Queue()
        self.watchers[user_id].add(queue)
        try:
            yield await self.snapshot(user_id)
            while not context.cancelled():
                event = await queue.get()
                yield event
        finally:
            self.watchers[user_id].discard(queue)
            if not self.watchers[user_id]:
                await self._drop_session(user_id)

    async def _drop_session(self, user_id: str) -> None:
        try:
            uid = uuid.UUID(user_id)
        except ValueError:
            return
        async with db.pool().acquire() as conn:
            await conn.execute("DELETE FROM queue_entries WHERE user_id = $1", uid)
            match = await conn.fetchrow(
                """
                SELECT * FROM matches
                WHERE status IN ('live', 'open') AND (player_a = $1 OR player_b = $1)
                ORDER BY started_at DESC
                LIMIT 1
                """,
                uid,
            )
            solo = await conn.fetchrow(
                """
                SELECT id FROM solo_runs
                WHERE user_id = $1 AND status = 'live'
                ORDER BY started_at DESC
                LIMIT 1
                """,
                uid,
            )
        if match is not None and match["status"] == "live":
            winner = match["player_b"] if match["player_a"] == uid else match["player_a"]
            await self._end_match(match["id"], winner, "forfeit", None, None)
        elif match is not None and match["status"] == "open":
            await self._mark_left(match["id"], uid)
        if solo is not None:
            await self._end_solo(solo["id"], "abandon", None, None)

    async def snapshot(self, user_id: str) -> matchup_pb2.GameEvent:
        try:
            uid = uuid.UUID(user_id)
        except ValueError:
            return _event("idle", {})
        async with db.pool().acquire() as conn:
            queued = await conn.fetchval("SELECT 1 FROM queue_entries WHERE user_id = $1", uid)
            match = await conn.fetchrow(
                """
                SELECT * FROM matches
                WHERE status IN ('live', 'open') AND (player_a = $1 OR player_b = $1)
                ORDER BY started_at DESC
                LIMIT 1
                """,
                uid,
            )
            solo = await conn.fetchrow(
                """
                SELECT * FROM solo_runs
                WHERE user_id = $1 AND status = 'live'
                ORDER BY started_at DESC
                LIMIT 1
                """,
                uid,
            )
            names = {}
            if match is not None:
                names = await self._names(conn, match["player_a"], match["player_b"])
        if match is not None and match["status"] == "live":
            return _event("matched", self._matched_payload(match, uid, names))
        if solo is not None:
            return _event("solo", self._solo_payload(solo))
        if match is not None and match["status"] == "open" and not self._has_left(match, uid):
            you_won = str(match["winner_id"]) == str(uid) if match["winner_id"] else False
            you_kicked = match["end_reason"] == "nsfw" and not you_won
            return _event("ended", self._ended_match(match, uid, you_won, you_kicked))
        if queued:
            return _event("queued", {})
        return _event("idle", {})

    async def _ratings_for(self, row, winner_id):
        if row["pool"] != "account":
            return None, None, None, None
        result = await self.board.ApplyResult(
            leaderboard_pb2.ApplyResultRequest(
                match_id=str(row["id"]),
                player_a=str(row["player_a"]),
                player_b=str(row["player_b"]),
                winner_id=str(winner_id),
            )
        )
        return (
            result.rating_a_before,
            result.rating_a_after,
            result.rating_b_before,
            result.rating_b_after,
        )

    async def _end_match(self, game_id, winner_id, reason, frame_key, outline_key, kicked_id=None):
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM matches WHERE id = $1 FOR UPDATE", game_id)
                if row is None:
                    return None
                if row["status"] != "live":
                    return row
                before_a, after_a, before_b, after_b = await self._ratings_for(row, winner_id)
                open_until = datetime.now(timezone.utc) + OPEN_ROOM
                updated = await conn.fetchrow(
                    """
                    UPDATE matches
                    SET status = 'open',
                        winner_id = $2,
                        end_reason = $3,
                        victory_frame_key = $4,
                        victory_outline_key = $5,
                        rating_a_before = $6,
                        rating_a_after = $7,
                        rating_b_before = $8,
                        rating_b_after = $9,
                        ended_at = now(),
                        open_until = $10
                    WHERE id = $1
                    RETURNING *
                    """,
                    game_id,
                    winner_id,
                    reason,
                    frame_key,
                    outline_key,
                    before_a,
                    after_a,
                    before_b,
                    after_b,
                    open_until,
                )
                await self._release(conn, game_id)
                base_url = await self._node_url(conn, updated["media_node_id"])
        for player in (updated["player_a"], updated["player_b"]):
            you_won = str(player) == str(winner_id)
            you_kicked = kicked_id is not None and str(player) == str(kicked_id)
            self.emit(player, "ended", self._ended_match(updated, player, you_won, you_kicked))
        if kicked_id is not None:
            await self.close_media(base_url, str(game_id), str(kicked_id))
        return updated

    async def _end_solo(self, game_id, outcome, frame_key, outline_key):
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM solo_runs WHERE id = $1 FOR UPDATE", game_id)
                if row is None:
                    return None
                if row["status"] != "live":
                    return row
                updated = await conn.fetchrow(
                    """
                    UPDATE solo_runs
                    SET status = 'closed',
                        outcome = $2,
                        victory_frame_key = $3,
                        victory_outline_key = $4,
                        ended_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    game_id,
                    outcome,
                    frame_key,
                    outline_key,
                )
                await self._release(conn, game_id)
                await self._release_node(conn, updated["media_node_id"])
                base_url = await self._node_url(conn, updated["media_node_id"])
        self.emit(updated["user_id"], "ended", self._ended_solo(updated))
        if outcome == "nsfw":
            await self.close_media(base_url, str(game_id), str(updated["user_id"]))
        return updated

    async def _lookup_game(self, game_id):
        async with db.pool().acquire() as conn:
            match = await conn.fetchrow("SELECT * FROM matches WHERE id = $1", game_id)
            if match is not None:
                return match, None
            solo = await conn.fetchrow("SELECT * FROM solo_runs WHERE id = $1", game_id)
            return None, solo

    async def ReportWin(self, request, context):
        try:
            game_id = uuid.UUID(request.game_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if not request.frame_key or not request.outline_key:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Victory objects are required.")
        match, solo = await self._lookup_game(game_id)
        if match is not None:
            if str(user_id) not in (str(match["player_a"]), str(match["player_b"])):
                await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Player is not in that match.")
            await self._end_match(game_id, user_id, "win", request.frame_key, request.outline_key)
            return _event("ended", {"game_id": str(game_id)})
        if solo is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Game not found.")
        if str(solo["user_id"]) != str(user_id):
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Player is not in that game.")
        await self._end_solo(game_id, "win", request.frame_key, request.outline_key)
        return _event("ended", {"game_id": str(game_id)})

    async def ReportDisconnect(self, request, context):
        try:
            game_id = uuid.UUID(request.game_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM matches WHERE id = $1", game_id)
        if row is not None:
            if str(user_id) not in (str(row["player_a"]), str(row["player_b"])):
                await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Player is not in that match.")
            if row["status"] == "live":
                winner = row["player_b"] if row["player_a"] == user_id else row["player_a"]
                await self._end_match(game_id, winner, "forfeit", None, None)
            elif row["status"] == "open":
                await self._mark_left(game_id, user_id)
            return _event("ended", {"game_id": str(game_id)})
        async with db.pool().acquire() as conn:
            solo = await conn.fetchrow("SELECT * FROM solo_runs WHERE id = $1", game_id)
        if solo is None or str(solo["user_id"]) != str(user_id):
            await context.abort(grpc.StatusCode.NOT_FOUND, "Game not found.")
        if solo["status"] == "live":
            await self._end_solo(game_id, "abandon", None, None)
        return _event("ended", {"game_id": str(game_id)})

    async def _mark_left(self, game_id, user_id) -> None:
        base_url = ""
        other = None
        closed = False
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("SELECT * FROM matches WHERE id = $1 FOR UPDATE", game_id)
                if row is None or row["status"] != "open":
                    return
                left_a = row["left_a"] or row["player_a"] == user_id
                left_b = row["left_b"] or row["player_b"] == user_id
                status = "closed" if left_a and left_b else "open"
                await conn.execute(
                    "UPDATE matches SET left_a = $2, left_b = $3, status = $4 WHERE id = $1",
                    game_id,
                    left_a,
                    left_b,
                    status,
                )
                base_url = await self._node_url(conn, row["media_node_id"])
                other = row["player_b"] if row["player_a"] == user_id else row["player_a"]
                closed = status == "closed"
        await self.close_media(base_url, str(game_id), str(user_id) if not closed else "*")
        if closed:
            self.emit(other, "closed", {"game_id": str(game_id)})
        else:
            self.emit(other, "opponent_left", {"game_id": str(game_id)})

    async def ReportNsfw(self, request, context):
        try:
            game_id = uuid.UUID(request.game_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        match, solo = await self._lookup_game(game_id)
        if match is None and solo is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Game not found.")
        if match is not None and str(user_id) not in (str(match["player_a"]), str(match["player_b"])):
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Player is not in that match.")
        if solo is not None and str(solo["user_id"]) != str(user_id):
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "Player is not in that game.")
        live = (match is not None and match["status"] == "live") or (solo is not None and solo["status"] == "live")
        if live:
            await self.account.AddViolation(
                account_pb2.AddViolationRequest(user_id=str(user_id), game_id=str(game_id), reason="nsfw")
            )
        if match is not None:
            winner = match["player_b"] if match["player_a"] == user_id else match["player_a"]
            await self._end_match(game_id, winner, "nsfw", None, None, kicked_id=user_id)
            return _event("ended", {"game_id": str(game_id)})
        await self._end_solo(game_id, "nsfw", None, None)
        return _event("ended", {"game_id": str(game_id)})

    async def GetGame(self, request, context):
        try:
            game_id = uuid.UUID(request.game_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            match = await conn.fetchrow("SELECT * FROM matches WHERE id = $1", game_id)
            if match is not None and user_id in (match["player_a"], match["player_b"]):
                return matchup_pb2.GameInfo(
                    game_id=str(match["id"]),
                    mode="match",
                    status=match["status"],
                    target=match["target_text"] or "",
                    media_base_url=await self._node_url(conn, match["media_node_id"]),
                    player_a=str(match["player_a"]),
                    player_b=str(match["player_b"]),
                    pool=match["pool"],
                )
            solo = await conn.fetchrow("SELECT * FROM solo_runs WHERE id = $1", game_id)
            if solo is not None and solo["user_id"] == user_id:
                return matchup_pb2.GameInfo(
                    game_id=str(solo["id"]),
                    mode="solo",
                    status=solo["status"],
                    target=solo["target_text"] or "",
                    media_base_url=await self._node_url(conn, solo["media_node_id"]),
                    player_a=str(solo["user_id"]),
                    player_b="",
                    pool="",
                )
        await context.abort(grpc.StatusCode.NOT_FOUND, "Game not found.")

    async def PublishToUser(self, request, context):
        try:
            payload = json.loads(request.payload_json or "{}")
        except json.JSONDecodeError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "payload_json must be JSON.")
        self.emit(request.user_id, request.type, payload)
        return matchup_pb2.Empty()

    async def RegisterMedia(self, request, context):
        await self._upsert_media(request)
        return matchup_pb2.Empty()

    async def HeartbeatMedia(self, request, context):
        await self._upsert_media(request)
        return matchup_pb2.Empty()

    async def _upsert_media(self, request) -> None:
        if not request.id or not request.base_url:
            return
        async with db.pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO media_nodes (id, base_url, advertise_host, load, last_heartbeat)
                VALUES ($1, $2, $3, $4, now())
                ON CONFLICT (id) DO UPDATE
                SET base_url = EXCLUDED.base_url,
                    advertise_host = EXCLUDED.advertise_host,
                    load = EXCLUDED.load,
                    last_heartbeat = now()
                """,
                request.id,
                request.base_url,
                request.advertise_host,
                request.load,
            )

    async def expire(self) -> None:
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                closed = await conn.fetch(
                    """
                    UPDATE matches
                    SET status = 'closed'
                    WHERE status = 'open' AND open_until < now()
                    RETURNING id, player_a, player_b, media_node_id
                    """
                )
                solos = await conn.fetch(
                    """
                    UPDATE solo_runs
                    SET status = 'closed', outcome = 'timeout', ended_at = now()
                    WHERE status = 'live' AND deadline_at < now() AND outcome IS NULL
                    RETURNING *
                    """
                )
                solo_ids = [row["id"] for row in solos]
                if solo_ids:
                    await conn.execute("DELETE FROM active_games WHERE game_id = ANY($1::uuid[])", solo_ids)
                node_ids = [row["media_node_id"] for row in list(closed) + list(solos) if row["media_node_id"]]
            urls = {}
            if node_ids:
                nodes = await conn.fetch(
                    "SELECT id, base_url FROM media_nodes WHERE id = ANY($1::text[])",
                    node_ids,
                )
                urls = {row["id"]: row["base_url"] for row in nodes}
            for row in list(closed) + list(solos):
                await self._release_node(conn, row["media_node_id"])
        for row in closed:
            self.emit(row["player_a"], "closed", {"game_id": str(row["id"])})
            self.emit(row["player_b"], "closed", {"game_id": str(row["id"])})
            await self.close_media(urls.get(row["media_node_id"], ""), str(row["id"]))
        for row in solos:
            self.emit(row["user_id"], "ended", self._ended_solo(row))
            await self.close_media(urls.get(row["media_node_id"], ""), str(row["id"]))


async def _deadlines(service: MatchupService) -> None:
    while True:
        await asyncio.sleep(1)
        try:
            await service.expire()
        except Exception:
            log.exception("deadline loop")


async def main() -> None:
    await db.init_pool()
    service = MatchupService()
    asyncio.create_task(_deadlines(service))
    server = grpc.aio.server()
    matchup_pb2_grpc.add_MatchupServicer_to_server(service, server)
    port = "0.0.0.0:50052"
    server.add_insecure_port(port)
    await server.start()
    log.info("matchup listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
