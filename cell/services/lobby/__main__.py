import asyncio
import logging

import grpc

from common import broker, bus, cell, db, health, outbox
from common.gen import lobby_pb2_grpc
from services.lobby import effects, heartbeat, reconciler
from services.lobby.handler import handle
from services.lobby.service import LobbyService
from services.lobby.webhook import serve

log = logging.getLogger("find_it_frenzy.lobby")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    outbox.configure("lobby")
    await db.init_pool(migrations=db.CELL)
    for name in broker.LEGACY_QUEUES:
        await bus.drop_queue(name)
    effects.register()
    # One lobby's events run in order. Different lobbies run side by side.
    await bus.consume(broker.LOBBY_QUEUE, handle, key=lambda body: body.get("lobby_id"))
    background = [
        asyncio.create_task(outbox.relay()),
        asyncio.create_task(reconciler.run()),
        asyncio.create_task(heartbeat.run()),
        asyncio.create_task(serve()),
        asyncio.create_task(health.beat("lobby", health.database(db.pool), bus.consumer(broker.LOBBY_QUEUE))),
    ]
    server = grpc.aio.server()
    lobby_pb2_grpc.add_LobbyServicer_to_server(LobbyService(), server)
    # Dual stack, since Railway's private network is IPv6.
    port = "[::]:50054"
    server.add_insecure_port(port)
    await server.start()
    log.info("lobby for cell %s in %s listening on %s", cell.CELL_ID, cell.REGION, port)
    try:
        await server.wait_for_termination()
    finally:
        for task in background:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
