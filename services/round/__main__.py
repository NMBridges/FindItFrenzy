import asyncio
import logging

import grpc

from common import bus, db
from common.gen import round_pb2_grpc
from services.round.clients import connect
from services.round.handler import handle, recover
from services.round.service import RoundService

log = logging.getLogger("find_it_frenzy.round")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    connect()
    await db.init_pool()
    await bus.consume("round.handler", handle)
    await recover()
    server = grpc.aio.server()
    round_pb2_grpc.add_RoundServicer_to_server(RoundService(), server)
    port = "0.0.0.0:50055"
    server.add_insecure_port(port)
    await server.start()
    log.info("round listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
