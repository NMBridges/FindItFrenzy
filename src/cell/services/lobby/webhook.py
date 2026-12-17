import asyncio
import logging
import os
import uuid

from common import bus, db, outbox
from utils.livekit import rooms

log = logging.getLogger("find_it_frenzy.lobby")
# On Railway, leave it unset to serve on the port Railway routes the lobby's public domain to.
WEBHOOK_PORT = int(os.environ.get("LIVEKIT_WEBHOOK_PORT") or os.environ.get("PORT") or "8092")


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
    if lines and lines[0].startswith("GET /health "):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return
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
        await _record("room_finished", lobby_id)
        return
    if not event.participant.identity:
        return
    identity = event.participant.identity
    joined = event.event == "participant_joined"
    if rooms.is_scanner(identity):
        await _record(
            "scanner_joined" if joined else "scanner_left",
            lobby_id,
            round_id=rooms.scanner_round(identity, lobby_id),
        )
        return
    try:
        user_id = uuid.UUID(identity)
    except ValueError:
        return
    # The handler asks LiveKit whether a leaving player is really gone, since one who reconnects
    # rejoins before their old connection's leave arrives. A lost webhook is caught by the reconciler.
    await _record("user_joined" if joined else "user_left", lobby_id, user_id)


async def _record(kind: str, lobby_id, user_id=None, round_id=None) -> None:
    # The outbox holds the event once LiveKit gets its 200, even if RabbitMQ is down.
    async with db.pool().acquire() as conn:
        await outbox.add(conn, f"game.{kind}", bus.game_body(kind, lobby_id, round_id=round_id, user_id=user_id))
