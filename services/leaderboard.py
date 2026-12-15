import asyncio
import logging
import uuid

import grpc

from common import db, elo
from common.gen import leaderboard_pb2, leaderboard_pb2_grpc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.leaderboard")
SOLO_DIFFICULTIES = ("easy", "medium", "hard", "impossible")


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

    async def ApplyResult(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        mode = request.mode or "duel"
        if mode == "duel":
            return await self._apply_duel(request, context, round_id)
        if mode == "solo":
            return await self._apply_solo(request, context, round_id)
        await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown mode.")

    async def _apply_duel(self, request, context, round_id):
        try:
            player_a = uuid.UUID(request.player_a)
            player_b = uuid.UUID(request.player_b)
            winner = uuid.UUID(request.winner_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if winner not in (player_a, player_b):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Winner is not in the match.")
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchrow("SELECT * FROM applied_results WHERE round_id = $1", round_id)
                if existing:
                    return _applied(existing)
                row_a = await _lock_duel(conn, player_a)
                row_b = await _lock_duel(conn, player_b)
                if row_a is None or row_b is None:
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Both players need ratings.")
                next_a, next_b = elo.apply(row_a["rating"], row_b["rating"], str(winner), str(player_a))
                await _set_duel(conn, player_a, next_a, winner == player_a)
                await _set_duel(conn, player_b, next_b, winner == player_b)
                await conn.execute(
                    """
                    INSERT INTO applied_results (
                        round_id, rating_a_before, rating_a_after, rating_b_before, rating_b_after
                    )
                    VALUES ($1, $2, $3, $4, $5)
                    """,
                    round_id,
                    row_a["rating"],
                    next_a,
                    row_b["rating"],
                    next_b,
                )
        log.info("applied duel %s %s -> %s, %s -> %s", round_id, row_a["rating"], next_a, row_b["rating"], next_b)
        return leaderboard_pb2.ApplyResultResponse(
            rating_a_before=row_a["rating"],
            rating_a_after=next_a,
            rating_b_before=row_b["rating"],
            rating_b_after=next_b,
        )

    async def _apply_solo(self, request, context, round_id):
        try:
            player = uuid.UUID(request.player_a)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if request.difficulty not in ("easy", "medium", "hard", "impossible"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown difficulty.")
        if request.winner_id and request.winner_id != request.player_a:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Winner is not in the round.")
        won = request.winner_id == request.player_a
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchrow("SELECT * FROM applied_results WHERE round_id = $1", round_id)
                if existing:
                    return _applied(existing)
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
                    request.difficulty,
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
        log.info("applied solo %s %s %s", round_id, request.difficulty, "win" if won else "loss")
        return leaderboard_pb2.ApplyResultResponse()


def _applied(row):
    return leaderboard_pb2.ApplyResultResponse(
        rating_a_before=row["rating_a_before"],
        rating_a_after=row["rating_a_after"],
        rating_b_before=row["rating_b_before"],
        rating_b_after=row["rating_b_after"],
    )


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


async def main() -> None:
    await db.init_pool()
    server = grpc.aio.server()
    leaderboard_pb2_grpc.add_LeaderboardServicer_to_server(LeaderboardService(), server)
    port = "0.0.0.0:50053"
    server.add_insecure_port(port)
    await server.start()
    log.info("leaderboard listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
