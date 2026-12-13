import asyncio
import logging
import uuid

import grpc

from hh import db, elo
from hh.gen import leaderboard_pb2, leaderboard_pb2_grpc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.leaderboard")


class LeaderboardService(leaderboard_pb2_grpc.LeaderboardServicer):
    async def Top(self, request, context):
        limit = request.limit or 20
        limit = max(1, min(limit, 100))
        async with db.pool().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT u.id, u.display_name, r.rating, r.wins, r.losses
                FROM ratings r
                JOIN users u ON u.id = r.user_id
                WHERE u.kind = 'account'
                ORDER BY r.rating DESC, r.wins DESC, u.display_name
                LIMIT $1
                """,
                limit,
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

    async def GetRating(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        async with db.pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT u.id, u.display_name, r.rating, r.wins, r.losses
                FROM ratings r
                JOIN users u ON u.id = r.user_id
                WHERE r.user_id = $1 AND u.kind = 'account'
                """,
                user_id,
            )
        if row is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "No rating for that account.")
        return leaderboard_pb2.Rating(
            user_id=str(row["id"]),
            display_name=row["display_name"],
            rating=row["rating"],
            wins=row["wins"],
            losses=row["losses"],
        )

    async def ApplyResult(self, request, context):
        try:
            match_id = uuid.UUID(request.match_id)
            player_a = uuid.UUID(request.player_a)
            player_b = uuid.UUID(request.player_b)
            winner = uuid.UUID(request.winner_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if winner not in (player_a, player_b):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Winner is not in the match.")
        async with db.pool().acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchrow("SELECT * FROM applied_results WHERE match_id = $1", match_id)
                if existing:
                    return leaderboard_pb2.ApplyResultResponse(
                        rating_a_before=existing["rating_a_before"],
                        rating_a_after=existing["rating_a_after"],
                        rating_b_before=existing["rating_b_before"],
                        rating_b_after=existing["rating_b_after"],
                    )
                row_a = await conn.fetchrow("SELECT rating FROM ratings WHERE user_id = $1 FOR UPDATE", player_a)
                row_b = await conn.fetchrow("SELECT rating FROM ratings WHERE user_id = $1 FOR UPDATE", player_b)
                if row_a is None or row_b is None:
                    await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Both players need ratings.")
                next_a, next_b = elo.apply(row_a["rating"], row_b["rating"], str(winner), str(player_a))
                await conn.execute(
                    """
                    UPDATE ratings
                    SET rating = $2,
                        wins = wins + $3,
                        losses = losses + $4,
                        updated_at = now()
                    WHERE user_id = $1
                    """,
                    player_a,
                    next_a,
                    1 if winner == player_a else 0,
                    0 if winner == player_a else 1,
                )
                await conn.execute(
                    """
                    UPDATE ratings
                    SET rating = $2,
                        wins = wins + $3,
                        losses = losses + $4,
                        updated_at = now()
                    WHERE user_id = $1
                    """,
                    player_b,
                    next_b,
                    1 if winner == player_b else 0,
                    0 if winner == player_b else 1,
                )
                await conn.execute(
                    """
                    INSERT INTO applied_results (
                        match_id, rating_a_before, rating_a_after, rating_b_before, rating_b_after
                    )
                    VALUES ($1, $2, $3, $4, $5)
                    """,
                    match_id,
                    row_a["rating"],
                    next_a,
                    row_b["rating"],
                    next_b,
                )
        log.info("applied %s %s -> %s, %s -> %s", match_id, row_a["rating"], next_a, row_b["rating"], next_b)
        return leaderboard_pb2.ApplyResultResponse(
            rating_a_before=row_a["rating"],
            rating_a_after=next_a,
            rating_b_before=row_b["rating"],
            rating_b_after=next_b,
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
