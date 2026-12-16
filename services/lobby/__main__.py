import asyncio
import logging

import grpc

from common import bus, db
from common.gen import lobby_pb2_grpc
from services.lobby.clients import connect
from services.lobby.handler import handle, recover, sweep
from services.lobby.service import LobbyService
from services.lobby.webhook import serve

log = logging.getLogger("find_it_frenzy.lobby")


async def _drop_round_queue() -> None:
    # The old round process left a durable queue bound to game.#. Without a consumer it fills forever.
    conn = await bus.connection()
    channel = await conn.channel()
    try:
        await channel.queue_delete("round.handler")
        log.info("removed round.handler queue")
    except Exception:
        log.info("round.handler queue already gone")
    finally:
        if not channel.is_closed:
            await channel.close()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    connect()
    await db.init_pool()
    await _drop_round_queue()
    await bus.consume("lobby.handler", handle)
    await recover()
    asyncio.create_task(sweep())
    asyncio.create_task(serve())
    server = grpc.aio.server()
    lobby_pb2_grpc.add_LobbyServicer_to_server(LobbyService(), server)
    port = "0.0.0.0:50054"
    server.add_insecure_port(port)
    await server.start()
    log.info("lobby listening on %s", port)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(main())
