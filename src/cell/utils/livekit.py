import logging
import os
from contextlib import asynccontextmanager
from datetime import timedelta

from livekit import api

from common.game import PLAYER

log = logging.getLogger("find_it_frenzy.livekit")

URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
PUBLIC_URL = os.environ.get("LIVEKIT_PUBLIC_URL", URL)
KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
SECRET = os.environ.get("LIVEKIT_API_SECRET", "dev-livekit-secret-dev-livekit-secret")


def _missing(exc: Exception) -> bool:
    return isinstance(exc, api.TwirpError) and exc.code == api.TwirpErrorCode.NOT_FOUND


class Rooms:
    """LiveKit rooms. No game rules.

    Changes raise on failure so the outbox retries them. A room or participant that is already
    gone counts as done, since every change here is a step toward it being gone or updated.
    """

    def __init__(self):
        self.webhooks = api.WebhookReceiver(api.TokenVerifier(KEY, SECRET))

    def token(self, identity: str, room: str, *, hidden: bool, publish: bool, publish_data: bool = False) -> str:
        return (
            api.AccessToken(KEY, SECRET)
            .with_identity(identity)
            .with_ttl(timedelta(hours=2))
            .with_grants(
                api.VideoGrants(
                    room_join=True,
                    room=room,
                    can_publish=publish,
                    can_subscribe=True,
                    can_publish_data=publish_data,
                    hidden=hidden,
                )
            )
            .to_jwt()
        )

    def player_token(self, user_id, lobby_id) -> str:
        return self.token(str(user_id), str(lobby_id), hidden=False, publish=True)

    def scanner_name(self, lobby_id, round_id) -> str:
        """One identity per round. Removing the scanner revokes this identity's token on LiveKit Cloud, and the next round must not share it."""
        return f"scanner-{lobby_id}-{round_id}"

    def is_scanner(self, identity: str) -> bool:
        return identity.startswith("scanner-")

    def scanner_round(self, identity: str, lobby_id) -> str | None:
        prefix = f"scanner-{lobby_id}-"
        if not identity.startswith(prefix):
            return None
        return identity[len(prefix):] or None

    @asynccontextmanager
    async def _client(self):
        client = api.LiveKitAPI(URL, KEY, SECRET)
        try:
            yield client
        finally:
            await client.aclose()

    async def create(self, lobby_id) -> None:
        async with self._client() as client:
            await client.room.create_room(api.CreateRoomRequest(name=str(lobby_id), empty_timeout=600))

    async def delete(self, lobby_id) -> None:
        async with self._client() as client:
            try:
                await client.room.delete_room(api.DeleteRoomRequest(room=str(lobby_id)))
            except Exception as exc:
                if not _missing(exc):
                    raise

    async def remove(self, lobby_id, identity: str) -> None:
        async with self._client() as client:
            try:
                await client.room.remove_participant(api.RoomParticipantIdentity(room=str(lobby_id), identity=identity))
            except Exception as exc:
                if not _missing(exc):
                    raise

    async def admit(self, lobby_id, identity: str) -> None:
        """Marks a participant as a player. Only the server can set this, so the scanner trusts it."""
        async with self._client() as client:
            try:
                await client.room.update_participant(
                    api.UpdateParticipantRequest(room=str(lobby_id), identity=identity, metadata=PLAYER)
                )
            except Exception as exc:
                if not _missing(exc):
                    raise

    async def metadata(self, lobby_id, value: str) -> None:
        async with self._client() as client:
            try:
                await client.room.update_room_metadata(api.UpdateRoomMetadataRequest(room=str(lobby_id), metadata=value))
            except Exception as exc:
                if not _missing(exc):
                    raise

    async def identities(self, lobby_id) -> set[str] | None:
        """Who is in the room. Empty when the room is gone, None when LiveKit could not be asked."""
        try:
            async with self._client() as client:
                listing = await client.room.list_participants(api.ListParticipantsRequest(room=str(lobby_id)))
        except Exception as exc:
            if _missing(exc):
                return set()
            log.warning("could not list %s: %s", lobby_id, exc)
            return None
        return {participant.identity for participant in listing.participants}

    async def participant_count(self) -> int | None:
        try:
            async with self._client() as client:
                listing = await client.room.list_rooms(api.ListRoomsRequest())
        except Exception as exc:
            log.warning("could not list rooms: %s", exc)
            return None
        return sum(room.num_participants for room in listing.rooms)


rooms = Rooms()
