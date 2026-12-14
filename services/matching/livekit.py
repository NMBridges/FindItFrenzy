import asyncio
import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import timedelta

import aio_pika
from livekit import api

from hh import broker

log = logging.getLogger("find_it_frenzy.matchup")

LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
LIVEKIT_PUBLIC_URL = os.environ.get("LIVEKIT_PUBLIC_URL", LIVEKIT_URL)
LIVEKIT_KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
LIVEKIT_SECRET = os.environ.get("LIVEKIT_API_SECRET", "dev-livekit-secret-dev-livekit-secret")
WEBHOOK_PORT = int(os.environ.get("LIVEKIT_WEBHOOK_PORT", "8092"))


class LiveKitMixin:
    def token_for(self, identity: str, room: str, *, hidden: bool, publish: bool) -> str:
        return (
            api.AccessToken(LIVEKIT_KEY, LIVEKIT_SECRET)
            .with_identity(identity)
            .with_ttl(timedelta(hours=2))
            .with_grants(
                api.VideoGrants(
                    room_join=True,
                    room=room,
                    can_publish=publish,
                    can_subscribe=True,
                    can_publish_data=False,
                    hidden=hidden,
                )
            )
            .to_jwt()
        )

    def scanner_identity(self, lobby_id) -> str:
        return f"scanner-{lobby_id}"

    def _livekit(self):
        return api.LiveKitAPI(LIVEKIT_URL, LIVEKIT_KEY, LIVEKIT_SECRET)

    async def create_room(self, lobby_id: str) -> None:
        client = self._livekit()
        try:
            await client.room.create_room(api.CreateRoomRequest(name=str(lobby_id), empty_timeout=600))
        except Exception:
            log.exception("could not create room %s", lobby_id)
        finally:
            await client.aclose()

    async def _remove_identity(self, lobby_id: str, identity: str) -> None:
        client = self._livekit()
        try:
            await client.room.remove_participant(
                api.RoomParticipantIdentity(room=str(lobby_id), identity=identity)
            )
        except Exception:
            log.exception("could not remove %s from %s", identity, lobby_id)
        finally:
            await client.aclose()

    async def _delete_room(self, lobby_id: str) -> None:
        client = self._livekit()
        try:
            await client.room.delete_room(api.DeleteRoomRequest(room=str(lobby_id)))
        except Exception:
            log.exception("could not delete room %s", lobby_id)
        finally:
            await client.aclose()

    async def _drop_scanner(self, lobby_id) -> None:
        await self._remove_identity(str(lobby_id), self.scanner_identity(lobby_id))

    async def _set_metadata(self, lobby_id, metadata: str) -> None:
        client = self._livekit()
        try:
            await client.room.update_room_metadata(
                api.UpdateRoomMetadataRequest(room=str(lobby_id), metadata=metadata)
            )
        except Exception:
            log.exception("could not set %s metadata to %s", lobby_id, metadata)
        finally:
            await client.aclose()

    async def _identities(self, lobby_id) -> set[str] | None:
        client = self._livekit()
        try:
            listing = await client.room.list_participants(api.ListParticipantsRequest(room=str(lobby_id)))
        except Exception:
            log.exception("could not list %s", lobby_id)
            return None
        finally:
            await client.aclose()
        return {participant.identity for participant in listing.participants}

    async def open_queue(self) -> None:
        connection = await aio_pika.connect_robust(broker.RABBIT_URL)
        channel = await connection.channel()
        await channel.declare_queue(broker.SCAN_QUEUE, durable=False)
        self.queue = channel

    async def _publish_job(self, payload: dict) -> None:
        if self.queue is None:
            await self.open_queue()
        await self.queue.default_exchange.publish(
            aio_pika.Message(body=json.dumps(payload).encode()),
            routing_key=broker.SCAN_QUEUE,
        )

    def _scan_job(self, lobby_id, round_id, players: list[str], target: str, secret: str) -> dict:
        return {
            "lobby_id": str(lobby_id),
            "round_id": str(round_id),
            "players": players,
            "target": target or "",
            "url": LIVEKIT_URL,
            "token": self.token_for(self.scanner_identity(lobby_id), str(lobby_id), hidden=True, publish=False),
            "secret": secret,
        }

    def _secret_ok(self, rnd, secret: str) -> bool:
        if rnd["clock_started_at"] is None:
            return False
        stored = rnd["report_secret_hash"] or ""
        if not stored or not secret:
            return False
        digest = hashlib.sha256(secret.encode()).hexdigest()
        return hmac.compare_digest(stored, digest)

    def _player_token(self, user_id, lobby_id) -> str:
        return self.token_for(str(user_id), str(lobby_id), hidden=False, publish=True)

    async def _finish_depart(self, left, user_id) -> None:
        if left is None:
            return
        if left["closed"]:
            await self._delete_room(left["lobby_id"])
            return
        await self._remove_identity(left["lobby_id"], str(user_id))
        for other in left["others"]:
            self.emit(other, "opponent_left", {"game_id": left["lobby_id"]})

    async def on_webhook(self, body: str, auth: str) -> None:
        event = self.webhooks.receive(body, auth)
        if event.event not in ("participant_joined", "participant_left"):
            return
        if not event.room.name or not event.participant.identity:
            return
        try:
            lobby_id = uuid.UUID(event.room.name)
        except ValueError:
            return
        identity = event.participant.identity
        if event.event == "participant_joined":
            await self._note_present(lobby_id, {identity})
            return
        asyncio.create_task(self._on_left(lobby_id, identity))

    async def serve_webhook(self) -> None:
        async def client(reader, writer):
            try:
                await self._webhook_request(reader, writer)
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

    async def _webhook_request(self, reader, writer) -> None:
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
            await self.on_webhook(body.decode(), auth)
        except Exception:
            log.exception("rejected livekit webhook")
            writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()

    async def _serve_webhook(self) -> None:
        try:
            await self.serve_webhook()
        except Exception:
            log.exception("webhook server stopped")
