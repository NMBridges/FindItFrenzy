import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone

import grpc

from common import db, health, store
from common.game import iso
from utils import elo
from utils.gen import leaderboard_pb2, leaderboard_pb2_grpc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.leaderboard")
SOLO_DIFFICULTIES = ("easy", "medium", "hard", "impossible")
_PAGE = 20
_PAGE_MAX = 50


class LeaderboardService(leaderboard_pb2_grpc.LeaderboardServicer):
    async def Top(self, request, context):
        limit = request.limit or 20
        limit = max(1, min(limit, 100))
        mode = request.mode
        difficulty = request.difficulty or None
        if mode == "duel":
            if difficulty is not None:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Duel ratings have no difficulty.")
        elif mode == "solo":
            if difficulty not in SOLO_DIFFICULTIES:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Solo ratings need a difficulty.")
        else:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown mode.")
        async with db.pool().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT u.id, u.display_name, r.rating, r.wins, r.losses
                FROM ratings r
                JOIN users u ON u.id = r.user_id
                WHERE u.kind = 'account' AND r.mode = $2 AND r.difficulty IS NOT DISTINCT FROM $3
                ORDER BY r.rating DESC, r.wins DESC, u.display_name
                LIMIT $1
                """,
                limit,
                mode,
                difficulty,
            )
        return leaderboard_pb2.TopResponse(
            ratings=[
                leaderboard_pb2.Rating(
                    user_id=str(row["id"]),
                    display_name=row["display_name"],
                    rating=row["rating"],
                    wins=row["wins"],
                    losses=row["losses"],
                )
                for row in rows
            ]
        )

    async def Ingest(self, request, context):
        try:
            result = json.loads(request.result_json)
            uuid.UUID(result["round_id"])
            uuid.UUID(result["lobby_id"])
        except (ValueError, KeyError, TypeError):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Malformed result.")
        try:
            ratings = await ingest(request.cell_id, result)
        except InvalidResult as exc:
            log.error("rejected result from %s: %s", request.cell_id, exc)
            await context.abort(grpc.StatusCode.ALREADY_EXISTS, str(exc))
        return leaderboard_pb2.IngestResponse(ratings_json=json.dumps(ratings))

    async def ListRounds(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
            before_id = uuid.UUID(request.before_id) if request.before_id else None
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if request.mode not in ("", "solo", "duel", "open"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown mode.")
        limit = min(request.limit if request.limit > 0 else _PAGE, _PAGE_MAX)
        async with db.pool().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT h.*, array_agg(p.user_id ORDER BY p.user_id) AS members
                FROM round_history_players mine
                JOIN round_history h ON h.round_id = mine.round_id
                JOIN round_history_players p ON p.round_id = h.round_id
                WHERE mine.user_id = $1
                  AND ($4 = '' OR h.kind = $4)
                  AND (
                      $2::uuid IS NULL
                      OR (h.started_at, h.round_id) < (
                          SELECT c.started_at, c.round_id FROM round_history c WHERE c.round_id = $2
                      )
                  )
                GROUP BY h.round_id
                ORDER BY h.started_at DESC, h.round_id DESC
                LIMIT $3
                """,
                user_id,
                before_id,
                limit,
                request.mode,
            )
        return leaderboard_pb2.RoundList(
            rounds=[
                leaderboard_pb2.RoundInfo(
                    round_id=str(row["round_id"]),
                    lobby_id=str(row["lobby_id"]),
                    status="resolved",
                    target=row["target"],
                    kind=row["kind"],
                    mode=row["mode"],
                    created_at=iso(row["started_at"]) or "",
                    members=[str(member) for member in row["members"]],
                    user_won=row["winner_id"] == user_id,
                    has_frame=row["frame_key"] is not None,
                )
                for row in rows
            ]
        )

    async def GetVictory(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT h.winner_id, h.frame_key, h.outline_key, d.status AS lobby_status
                FROM round_history_players p
                JOIN round_history h ON h.round_id = p.round_id
                LEFT JOIN lobby_directory d ON d.lobby_id = h.lobby_id
                WHERE p.round_id = $1 AND p.user_id = $2
                """,
                round_id,
                user_id,
            )
        # The winner keeps their frame. Everyone else in the round sees it while the lobby is open.
        allowed = (
            row is not None
            and row["frame_key"] is not None
            and (row["winner_id"] == user_id or row["lobby_status"] == "open")
        )
        if not allowed:
            return leaderboard_pb2.VictoryResponse(allowed=False)
        return leaderboard_pb2.VictoryResponse(
            allowed=True, frame_key=row["frame_key"], outline_key=row["outline_key"] or ""
        )

    async def AttachFrame(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        try:
            await attach_frame(request.cell_id, round_id)
        except InvalidResult as exc:
            log.error("rejected frame for %s from %s: %s", request.round_id, request.cell_id, exc)
            await context.abort(grpc.StatusCode.ALREADY_EXISTS, str(exc))
        except FrameNotReady:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Round result is not recorded yet.")
        return leaderboard_pb2.AttachFrameResponse()


class InvalidResult(ValueError):
    """A result that can never be applied. Retrying it would not help."""


class FrameNotReady(Exception):
    """The round's result is not in the history yet. Trying again will find it."""


async def apply(result: dict) -> dict:
    """Applies a round's result once. Returns each rated player's rating before and after."""
    round_id = uuid.UUID(result["round_id"])
    mode = result.get("mode") or "duel"
    if mode == "duel":
        return await _apply_duel(result, round_id)
    if mode == "solo":
        return await _apply_solo(result, round_id)
    raise InvalidResult(f"unknown mode {mode!r}")


async def _apply_duel(result: dict, round_id) -> dict:
    player_a = uuid.UUID(result["player_a"])
    player_b = uuid.UUID(result["player_b"])
    winner = uuid.UUID(result["winner_id"])
    if winner not in (player_a, player_b):
        raise InvalidResult(f"winner of {round_id} is not in the match")
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow("SELECT * FROM applied_results WHERE round_id = $1", round_id)
            if existing:
                return _duel_ratings(player_a, player_b, existing)
            row_a = await _lock_duel(conn, player_a)
            row_b = await _lock_duel(conn, player_b)
            next_a, next_b = elo.apply(row_a["rating"], row_b["rating"], str(winner), str(player_a))
            await _set_duel(conn, player_a, next_a, winner == player_a)
            await _set_duel(conn, player_b, next_b, winner == player_b)
            applied = await conn.fetchrow(
                """
                INSERT INTO applied_results (
                    round_id, rating_a_before, rating_a_after, rating_b_before, rating_b_after
                )
                VALUES ($1, $2, $3, $4, $5)
                RETURNING *
                """,
                round_id,
                row_a["rating"],
                next_a,
                row_b["rating"],
                next_b,
            )
    log.info("applied duel %s %s -> %s, %s -> %s", round_id, row_a["rating"], next_a, row_b["rating"], next_b)
    return _duel_ratings(player_a, player_b, applied)


async def _apply_solo(result: dict, round_id) -> dict:
    player = uuid.UUID(result["player_a"])
    difficulty = result.get("difficulty")
    if difficulty not in SOLO_DIFFICULTIES:
        raise InvalidResult(f"unknown difficulty {difficulty!r}")
    winner = result.get("winner_id") or ""
    if winner and winner != result["player_a"]:
        raise InvalidResult(f"winner of {round_id} is not in the round")
    won = winner == result["player_a"]
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow("SELECT * FROM applied_results WHERE round_id = $1", round_id)
            if existing:
                return {}
            await conn.execute(
                """
                INSERT INTO ratings (user_id, mode, difficulty, wins, losses)
                VALUES ($1, 'solo', $2, $3, $4)
                ON CONFLICT (user_id, mode, difficulty) DO UPDATE
                SET wins = ratings.wins + EXCLUDED.wins,
                    losses = ratings.losses + EXCLUDED.losses,
                    updated_at = now()
                """,
                player,
                difficulty,
                1 if won else 0,
                0 if won else 1,
            )
            await conn.execute(
                """
                INSERT INTO applied_results (
                    round_id, rating_a_before, rating_a_after, rating_b_before, rating_b_after
                )
                VALUES ($1, 0, 0, 0, 0)
                """,
                round_id,
            )
    log.info("applied solo %s %s %s", round_id, difficulty, "win" if won else "loss")
    return {}


def _duel_ratings(player_a, player_b, row) -> dict:
    return {
        str(player_a): {"before": row["rating_a_before"], "after": row["rating_a_after"]},
        str(player_b): {"before": row["rating_b_before"], "after": row["rating_b_after"]},
    }


async def _lock_duel(conn, user_id):
    return await conn.fetchrow(
        """
        INSERT INTO ratings (user_id, mode, rating, wins, losses)
        VALUES ($1, 'duel', 1000, 0, 0)
        ON CONFLICT (user_id, mode, difficulty) DO UPDATE
        SET rating = ratings.rating
        RETURNING rating
        """,
        user_id,
    )


async def _set_duel(conn, user_id, rating: int, won: bool) -> None:
    await conn.execute(
        """
        UPDATE ratings
        SET rating = $2,
            wins = wins + $3,
            losses = losses + $4,
            updated_at = now()
        WHERE user_id = $1 AND mode = 'duel' AND difficulty IS NULL
        """,
        user_id,
        rating,
        1 if won else 0,
        0 if won else 1,
    )


def _time(raw: str | None):
    return datetime.fromisoformat(raw) if raw else None


def _uuid_or_none(raw: str | None):
    return uuid.UUID(raw) if raw else None


async def record(cell_id: str, result: dict) -> bool:
    """Adds a finished round to the history. False when another cell already sent a round with its id."""
    round_id = uuid.UUID(result["round_id"])
    has_frame = bool(result.get("has_frame")) and result.get("end_reason") == "found"
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            owner = await conn.fetchval(
                """
                INSERT INTO round_history (
                    round_id, cell_id, lobby_id, kind, mode, target, target_article, difficulty,
                    winner_id, end_reason, frame_key, outline_key, started_at, resolved_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
                ON CONFLICT (round_id) DO UPDATE SET round_id = EXCLUDED.round_id
                RETURNING cell_id
                """,
                round_id,
                cell_id,
                uuid.UUID(result["lobby_id"]),
                result.get("kind") or "",
                result.get("mode") or "",
                result.get("target") or "",
                result.get("target_article") or "",
                result.get("round_difficulty") or result.get("difficulty") or "",
                _uuid_or_none(result.get("winner_id")),
                result.get("end_reason") or "",
                store.frame_key(round_id) if has_frame else None,
                store.outline_key(round_id) if has_frame else None,
                _time(result.get("created_at")) or datetime.now(timezone.utc),
                _time(result.get("resolved_at")),
            )
            if owner != cell_id:
                return False
            await conn.execute(
                """
                INSERT INTO round_history_players (round_id, user_id)
                SELECT $1, user_id FROM unnest($2::uuid[]) AS user_id
                ON CONFLICT (round_id, user_id) DO NOTHING
                """,
                round_id,
                list(result.get("participants") or []),
            )
    if has_frame:
        # Keeps the frame past the lifecycle rule that clears frames of rounds never reported.
        await asyncio.to_thread(store.keep, store.connect(timeout=5), store.frame_key(round_id), store.outline_key(round_id))
    return True


async def attach_frame(cell_id: str, round_id) -> None:
    """Points a found round's history at its victory picture, once the result itself is recorded."""
    frame = store.frame_key(round_id)
    outline = store.outline_key(round_id)
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE round_history
            SET frame_key = $3, outline_key = $4
            WHERE round_id = $1 AND cell_id = $2 AND end_reason = 'found' AND frame_key IS NULL
            RETURNING round_id
            """,
            round_id,
            cell_id,
            frame,
            outline,
        )
        if row is None:
            existing = await conn.fetchrow(
                "SELECT cell_id, end_reason, frame_key FROM round_history WHERE round_id = $1",
                round_id,
            )
            if existing is None:
                raise FrameNotReady(str(round_id))
            if existing["cell_id"] != cell_id:
                raise InvalidResult(f"round {round_id} was already sent by another cell")
            if existing["end_reason"] != "found":
                return
            if existing["frame_key"] is None:
                raise FrameNotReady(str(round_id))
    await asyncio.to_thread(store.keep, store.connect(timeout=5), frame, outline)


async def ingest(cell_id: str, result: dict) -> dict:
    if not await record(cell_id, result):
        raise InvalidResult(f"round {result['round_id']} was already sent by another cell")
    if not result.get("mode"):
        return {}
    try:
        ratings = await apply(result)
    except InvalidResult:
        log.exception("round %s from %s counts for no rating", result["round_id"], cell_id)
        return {}
    async with db.pool().acquire() as conn:
        for user_id, change in ratings.items():
            await conn.execute(
                """
                UPDATE round_history_players SET rating_before = $3, rating_after = $4
                WHERE round_id = $1 AND user_id = $2
                """,
                uuid.UUID(result["round_id"]),
                uuid.UUID(user_id),
                change["before"],
                change["after"],
            )
    return ratings


async def main() -> None:
    await db.init_pool()
    asyncio.create_task(health.beat("leaderboard", health.database(db.pool)))
    server = grpc.aio.server()
    leaderboard_pb2_grpc.add_LeaderboardServicer_to_server(LeaderboardService(), server)
    # Dual stack, since Railway's private network is IPv6.
    port = "[::]:50053"
    server.add_insecure_port(port)
    await server.start()
    log.info("leaderboard listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
