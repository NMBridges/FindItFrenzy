import asyncio
import logging
import os
import uuid

from common import bus
from common.livekit import rooms

log = logging.getLogger("find_it_frenzy.lobby")
WEBHOOK_PORT = int(os.environ.get("LIVEKIT_WEBHOOK_PORT", "8092"))


async def serve() -> None:
    async def client(reader, writer):
        try:
            await _request(reader, writer)
        except Exception:
            log.exception("webhook failed")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(client, "0.0.0.0", WEBHOOK_PORT)
    log.info("livekit webhook on %s", WEBHOOK_PORT)
    async with server:
        await server.serve_forever()


async def _request(reader, writer) -> None:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head.decode("latin1").split("\r\n")
    if not lines or not lines[0].startswith("POST "):
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0") or "0")
    body = await reader.readexactly(length) if length else b""
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        auth = auth[7:]
    try:
        await _event(body.decode(), auth)
    except Exception:
        log.exception("rejected livekit webhook")
        writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    await writer.drain()


async def _event(body: str, auth: str) -> None:
    event = rooms.webhooks.receive(body, auth)
    if event.event not in ("participant_joined", "participant_left", "room_finished"):
        return
    if not event.room.name:
        return
    try:
        lobby_id = uuid.UUID(event.room.name)
    except ValueError:
        return
    # An empty room closes on its own. Nobody joined, so there is no participant to report.
    if event.event == "room_finished":
        await bus.publish_game("room_finished", lobby_id)
        return
    if not event.participant.identity:
        return
    identity = event.participant.identity
    scanner = identity == rooms.scanner_name(lobby_id)
    if event.event == "participant_joined":
        if scanner:
            await bus.publish_game("scanner_joined", lobby_id)
            return
        try:
            user_id = uuid.UUID(identity)
        except ValueError:
            return
        await bus.publish_game("user_joined", lobby_id, user_id=user_id)
        return

    async def departed() -> None:
        await asyncio.sleep(0.5)
        present = await rooms.identities(lobby_id)
        if present is None or identity in present:
            return
        if scanner:
            await bus.publish_game("scanner_left", lobby_id)
            return
        try:
            user_id = uuid.UUID(identity)
        except ValueError:
            return
        await bus.publish_game("user_left", lobby_id, user_id=user_id)

    asyncio.create_task(departed())
