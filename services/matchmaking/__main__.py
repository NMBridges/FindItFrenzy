import asyncio
import logging

import grpc

from common import db
from common.gen import matchmaking_pb2_grpc
from services.matchmaking.clients import connect
from services.matchmaking.service import MatchmakingService

log = logging.getLogger("find_it_frenzy.matchmaking")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    connect()
    await db.init_pool()
    server = grpc.aio.server()
    matchmaking_pb2_grpc.add_MatchmakingServicer_to_server(MatchmakingService(), server)
    port = "0.0.0.0:50052"
    server.add_insecure_port(port)
    await server.start()
    log.info("matchmaking listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
