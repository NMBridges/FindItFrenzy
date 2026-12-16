import logging
import os
from datetime import timedelta

from livekit import api

from common.game import PLAYER

log = logging.getLogger("find_it_frenzy.livekit")

URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
PUBLIC_URL = os.environ.get("LIVEKIT_PUBLIC_URL", URL)
KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
SECRET = os.environ.get("LIVEKIT_API_SECRET", "dev-livekit-secret-dev-livekit-secret")


class Rooms:
    """LiveKit rooms. No game rules."""

    def __init__(self):
        self.webhooks = api.WebhookReceiver(api.TokenVerifier(KEY, SECRET))

    def token(self, identity: str, room: str, *, hidden: bool, publish: bool) -> str:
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
                    can_publish_data=False,
                    hidden=hidden,
                )
            )
            .to_jwt()
        )

    def player_token(self, user_id, lobby_id) -> str:
        return self.token(str(user_id), str(lobby_id), hidden=False, publish=True)

    def scanner_name(self, lobby_id) -> str:
        return f"scanner-{lobby_id}"

    def _client(self):
        return api.LiveKitAPI(URL, KEY, SECRET)

    async def create(self, lobby_id) -> None:
        client = self._client()
        try:
            await client.room.create_room(api.CreateRoomRequest(name=str(lobby_id), empty_timeout=600))
        except Exception:
            log.exception("could not create room %s", lobby_id)
        finally:
            await client.aclose()

    async def delete(self, lobby_id) -> None:
        client = self._client()
        try:
            await client.room.delete_room(api.DeleteRoomRequest(room=str(lobby_id)))
        except Exception:
            log.exception("could not delete room %s", lobby_id)
        finally:
            await client.aclose()

    async def remove(self, lobby_id, identity: str) -> None:
        client = self._client()
        try:
            await client.room.remove_participant(
                api.RoomParticipantIdentity(room=str(lobby_id), identity=identity)
            )
        except Exception:
            log.exception("could not remove %s from %s", identity, lobby_id)
        finally:
            await client.aclose()

    async def admit(self, lobby_id, identity: str) -> None:
        """Marks a participant as a player. Only the server can set this, so the scanner trusts it."""
        client = self._client()
        try:
            await client.room.update_participant(
                api.UpdateParticipantRequest(room=str(lobby_id), identity=identity, metadata=PLAYER)
            )
        except Exception:
            log.exception("could not admit %s to %s", identity, lobby_id)
        finally:
            await client.aclose()

    async def metadata(self, lobby_id, value: str) -> None:
        client = self._client()
        try:
            await client.room.update_room_metadata(
                api.UpdateRoomMetadataRequest(room=str(lobby_id), metadata=value)
            )
        except Exception:
            log.exception("could not set %s metadata to %s", lobby_id, value)
        finally:
            await client.aclose()

    async def identities(self, lobby_id) -> set[str] | None:
        client = self._client()
        try:
            listing = await client.room.list_participants(api.ListParticipantsRequest(room=str(lobby_id)))
        except Exception:
            log.exception("could not list %s", lobby_id)
            return None
        finally:
            await client.aclose()
        return {participant.identity for participant in listing.participants}


rooms = Rooms()
