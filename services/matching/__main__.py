import asyncio
import logging

import grpc

from hh import db
from hh.gen import matchup_pb2_grpc
from services.matching.service import MatchupService

log = logging.getLogger("find_it_frenzy.matchup")


async def _deadlines(service: MatchupService) -> None:
    while True:
        await asyncio.sleep(1)
        try:
            await service.expire()
        except Exception:
            log.exception("deadline loop")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    await db.init_pool()
    service = MatchupService()
    await service.open_queue()
    asyncio.create_task(_deadlines(service))
    asyncio.create_task(service._serve_webhook())
    server = grpc.aio.server()
    matchup_pb2_grpc.add_MatchupServicer_to_server(service, server)
    port = "0.0.0.0:50052"
    server.add_insecure_port(port)
    await server.start()
    log.info("matchup listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
