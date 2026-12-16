import asyncio
import logging

import grpc

from common import db, health, outbox
from common.gen import matchmaking_pb2_grpc
from services.matchmaking import queue
from services.matchmaking.service import MatchmakingService

log = logging.getLogger("find_it_frenzy.matchmaking")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    outbox.configure("matchmaking")
    await db.init_pool()
    outbox.register("lobby_create", queue.deliver_match)
    background = [
        asyncio.create_task(outbox.relay()),
        asyncio.create_task(queue.pair_loop()),
        asyncio.create_task(health.beat("matchmaking", health.database(db.pool))),
    ]
    server = grpc.aio.server()
    matchmaking_pb2_grpc.add_MatchmakingServicer_to_server(MatchmakingService(), server)
    # Dual stack, since Railway's private network is IPv6.
    port = "[::]:50052"
    server.add_insecure_port(port)
    await server.start()
    log.info("matchmaking listening on %s", port)
    try:
        await server.wait_for_termination()
    finally:
        for task in background:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
