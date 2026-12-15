import asyncio
import logging

import grpc

from common import db
from common.gen import matching_pb2_grpc
from services.matching.clients import connect
from services.matching.service import MatchingService

log = logging.getLogger("find_it_frenzy.matching")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    connect()
    await db.init_pool()
    server = grpc.aio.server()
    matching_pb2_grpc.add_MatchingServicer_to_server(MatchingService(), server)
    port = "0.0.0.0:50052"
    server.add_insecure_port(port)
    await server.start()
    log.info("matching listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
