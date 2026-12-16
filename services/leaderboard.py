import asyncio
import json
import logging
import uuid

import aio_pika
import grpc

from common import broker, bus, db, elo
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


class InvalidResult(ValueError):
    """A result that can never be applied. Retrying it would not help."""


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


async def consume() -> None:
    connection = await aio_pika.connect_robust(broker.RABBIT_URL)
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=1)
    queue = await channel.declare_queue(broker.RESULTS_QUEUE, durable=True)

    async def on_result(message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            result = json.loads(message.body)
            ratings = await apply(result)
            # The lobby records the change and tells the players. Ack only once it is on its way.
            await bus.publish_game(
                "ratings_applied",
                result["lobby_id"],
                round_id=result["round_id"],
                payload={"ratings": ratings},
            )
        except (ValueError, KeyError):
            log.exception("dropped result %r", message.body)
            await message.reject(requeue=False)
            return
        except Exception:
            log.exception("could not apply result %r", message.body)
            await asyncio.sleep(1)
            await message.nack(requeue=True)
            return
        await message.ack()

    await queue.consume(on_result)
    log.info("consuming %s", broker.RESULTS_QUEUE)


async def main() -> None:
    await db.init_pool()
    await consume()
    server = grpc.aio.server()
    leaderboard_pb2_grpc.add_LeaderboardServicer_to_server(LeaderboardService(), server)
    port = "0.0.0.0:50053"
    server.add_insecure_port(port)
    await server.start()
    log.info("leaderboard listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
