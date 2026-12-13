import asyncio
import datetime
import io
import json
import logging
import os
import random
import time
import uuid

import aio_pika
import cv2
import grpc
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from livekit import api, rtc
from minio import Minio
from pydantic import BaseModel

from hh import broker, picture, signing
from hh.gen import matchup_pb2, matchup_pb2_grpc
from hh.scan import ScanState

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logging.getLogger("livekit").setLevel(logging.ERROR)
log = logging.getLogger("find_it_frenzy.media")

DIFF_THRESHOLD = float(os.environ.get("FRAME_DIFF_THRESHOLD", "8"))
SCAN_HZ = float(os.environ.get("SCAN_HZ", "4"))
SCAN_INTERVAL = 1 / SCAN_HZ if SCAN_HZ > 0 else 0
NODE_ID = os.environ.get("MEDIA_NODE_ID", uuid.uuid4().hex[:8])
BASE_URL = os.environ.get("MEDIA_BASE_URL", "http://127.0.0.1:8090")
MATCHUP = os.environ.get("MATCHUP_GRPC", "127.0.0.1:50052")
MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000")
MINIO_ACCESS = os.environ.get("MINIO_ACCESS_KEY", "house")
MINIO_SECRET = os.environ.get("MINIO_SECRET_KEY", "househunt-secret")
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "finditfrenzy")
MINIO_SECURE = os.environ.get("MINIO_SECURE", "0") == "1"
LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
LIVEKIT_PUBLIC_URL = os.environ.get("LIVEKIT_PUBLIC_URL", "ws://127.0.0.1:7880")
LIVEKIT_KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
LIVEKIT_SECRET = os.environ.get("LIVEKIT_API_SECRET", "dev-livekit-secret-dev-livekit-secret")
COUNTDOWN_SECONDS = 3
MEDIUM = rtc.VideoQuality.VIDEO_QUALITY_MEDIUM


def token_for(identity: str, room: str, *, hidden: bool, publish: bool) -> str:
    return (
        api.AccessToken(LIVEKIT_KEY, LIVEKIT_SECRET)
        .with_identity(identity)
        .with_ttl(datetime.timedelta(hours=2))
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


def prefer_medium(publication: rtc.RemoteTrackPublication) -> None:
    if publication.kind != rtc.TrackKind.KIND_VIDEO:
        return
    try:
        publication.set_video_quality(MEDIUM)
    except ValueError:
        pass


class JoinRequest(BaseModel):
    game_id: str
    user_id: str
    target: str = ""
    mode: str = "match"


class CloseRequest(BaseModel):
    game_id: str
    user_id: str = "*"


class Feed:
    def __init__(self, user_id: str, room: "Room"):
        self.user_id = user_id
        self.room = room
        self.session_id = f"{room.game_id}.{user_id}"
        self.scan = ScanState()
        self.tasks: list[asyncio.Task] = []
        self.closed = False
        self.reported = False
        self.reading = False
        self.latest = None
        self.frame_event = asyncio.Event()
        self.inflight = False
        self.inflight_seq = 0
        self.inflight_jpeg = b""
        self.inflight_small = None
        self.nsfw_inflight = False
        self.nsfw_seq = 0
        self.seq = 0

    async def shutdown(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.frame_event.set()
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


class Room:
    def __init__(self, game_id: str, target: str, mode: str):
        self.game_id = game_id
        self.target = target
        self.mode = mode
        self.feeds: dict[str, Feed] = {}
        self.rtc: rtc.Room | None = None
        self.inference = False
        self.started = False
        self.over = False
        self.closing = False

    def needed(self) -> int:
        return 1 if self.mode == "solo" else 2


class MediaApp:
    def __init__(self):
        self.rooms: dict[str, Room] = {}
        self.by_session: dict[str, Feed] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.channel = None
        self.reply_name = ""
        self.matchup = None
        self.minio = Minio(MINIO_ENDPOINT, access_key=MINIO_ACCESS, secret_key=MINIO_SECRET, secure=MINIO_SECURE)

    def lock_for(self, game_id: str) -> asyncio.Lock:
        lock = self.locks.get(game_id)
        if lock is None:
            lock = asyncio.Lock()
            self.locks[game_id] = lock
        return lock

    def connected_players(self, room: Room) -> int:
        if room.rtc is None:
            return 0
        return sum(1 for identity in room.rtc.remote_participants if not identity.startswith("scanner"))

    async def connect_scanner(self, room: Room) -> None:
        rtc_room = rtc.Room()
        room.rtc = rtc_room

        @rtc_room.on("participant_connected")
        def on_participant(participant: rtc.RemoteParticipant):
            asyncio.create_task(self.player_joined(room, participant.identity))

        @rtc_room.on("participant_disconnected")
        def on_left(participant: rtc.RemoteParticipant):
            asyncio.create_task(self.player_left(room, participant.identity))

        @rtc_room.on("track_published")
        def on_published(publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant):
            self.follow(room, publication, participant)

        @rtc_room.on("track_subscribed")
        def on_subscribed(track: rtc.Track, publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant):
            if track.kind != rtc.TrackKind.KIND_VIDEO:
                return
            prefer_medium(publication)
            self.read_track(room, participant.identity, track)

        token = token_for(f"scanner-{NODE_ID}", room.game_id, hidden=True, publish=False)
        await rtc_room.connect(LIVEKIT_URL, token, options=rtc.RoomOptions(auto_subscribe=False))
        log.info("scanner in %s", room.game_id)
        for participant in list(rtc_room.remote_participants.values()):
            await self.player_joined(room, participant.identity)
            for publication in participant.track_publications.values():
                self.follow(room, publication, participant)

    def follow(self, room: Room, publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant) -> None:
        if room.closing or participant.identity.startswith("scanner"):
            return
        if publication.kind == rtc.TrackKind.KIND_VIDEO:
            prefer_medium(publication)
            if not publication.subscribed:
                publication.set_subscribed(True)
            self.read_track(room, participant.identity, publication.track)
        elif publication.subscribed:
            publication.set_subscribed(False)

    def read_track(self, room: Room, user_id: str, track: rtc.Track | None) -> None:
        if track is None or track.kind != rtc.TrackKind.KIND_VIDEO:
            return
        feed = room.feeds.get(user_id)
        if feed is None or feed.closed or feed.reading:
            return
        feed.reading = True
        feed.tasks.append(asyncio.create_task(self.recv(feed, track)))

    async def player_joined(self, room: Room, user_id: str) -> None:
        if room.closing or user_id.startswith("scanner"):
            return
        await self.maybe_start(room)

    async def player_left(self, room: Room, user_id: str) -> None:
        if room.closing or user_id.startswith("scanner"):
            return
        # A second tab with the same identity replaces the first connection.
        # Give that replacement a moment to show up before ending the round.
        await asyncio.sleep(0.5)
        if room.closing or room.rtc is None or user_id in room.rtc.remote_participants:
            return
        feed = room.feeds.get(user_id)
        if feed is not None:
            await self.drop(feed)
        if room.feeds and all(item.closed for item in room.feeds.values()):
            await self.shutdown_room(room)

    async def recv(self, feed: Feed, track: rtc.Track) -> None:
        stream = rtc.VideoStream(track, format=rtc.VideoBufferType.RGB24)
        try:
            async for event in stream:
                if feed.closed:
                    return
                frame = event.frame
                try:
                    rgb = np.frombuffer(frame.data, dtype=np.uint8).reshape((frame.height, frame.width, 3))
                    image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                except ValueError:
                    log.warning("unexpected frame from %s", feed.session_id)
                    continue
                feed.latest = image
                feed.frame_event.set()
                self.schedule_nsfw(feed, image)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("video track failed for %s", feed.session_id)
        finally:
            feed.reading = False
            await stream.aclose()

    async def maybe_start(self, room: Room) -> None:
        if room.started or room.over or room.closing or self.connected_players(room) < room.needed():
            return
        room.started = True
        await self.announce_countdown(room)
        await asyncio.sleep(COUNTDOWN_SECONDS)
        if room.over or room.closing:
            room.started = False
            return
        feed = next((item for item in room.feeds.values() if not item.closed), None)
        if feed is None:
            room.started = False
            return
        try:
            await self.matchup.StartClock(
                matchup_pb2.PlayerGameRequest(game_id=room.game_id, user_id=feed.user_id)
            )
        except Exception:
            log.exception("could not start %s", room.game_id)
            room.started = False
            return
        room.inference = True
        for item in room.feeds.values():
            if not item.closed:
                item.frame_event.set()
        log.info("game %s started", room.game_id)

    async def announce_countdown(self, room: Room) -> None:
        payload = json.dumps({"game_id": room.game_id, "seconds": COUNTDOWN_SECONDS})
        for feed in list(room.feeds.values()):
            if feed.closed:
                continue
            try:
                await self.matchup.PublishToUser(
                    matchup_pb2.PublishRequest(user_id=feed.user_id, type="countdown", payload_json=payload)
                )
            except Exception:
                log.exception("could not announce countdown for %s", room.game_id)

    def schedule_nsfw(self, feed: Feed, image) -> None:
        if not feed.room.inference or feed.nsfw_inflight or feed.scan.kicked or feed.scan.won:
            return
        if random.random() >= feed.scan.nsfw_rate:
            return
        feed.nsfw_inflight = True
        feed.nsfw_seq += 1
        asyncio.create_task(self.send_nsfw(feed, image, feed.nsfw_seq))

    async def send_nsfw(self, feed: Feed, image, seq: int) -> None:
        try:
            jpeg = await asyncio.to_thread(picture.encode_jpeg, image)
            if not jpeg or feed.closed:
                feed.nsfw_inflight = False
                return
            await self.channel.default_exchange.publish(
                aio_pika.Message(
                    body=jpeg,
                    headers={"seq": seq, "session": feed.session_id},
                    reply_to=self.reply_name,
                ),
                routing_key=broker.NSFW_QUEUE,
            )
        except Exception:
            log.exception("nsfw publish failed")
            feed.nsfw_inflight = False

    async def publish(self, feed: Feed) -> None:
        next_scan = 0.0
        while not feed.closed:
            await feed.frame_event.wait()
            if feed.closed:
                return
            if not feed.room.inference:
                feed.frame_event.clear()
                continue
            delay = next_scan - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
                if feed.closed:
                    return
                if not feed.room.inference:
                    feed.frame_event.clear()
                    continue
            if feed.inflight:
                await asyncio.sleep(0.05)
                continue
            feed.frame_event.clear()
            frame = feed.latest
            if frame is None:
                continue
            small = await asyncio.to_thread(picture.downscale, frame)
            if not feed.scan.should_scan(small, DIFF_THRESHOLD):
                continue
            jpeg = await asyncio.to_thread(picture.encode_jpeg, frame)
            if feed.closed or not jpeg:
                continue
            if feed.frame_event.is_set() and not feed.scan.confirming:
                continue
            feed.seq += 1
            feed.inflight = True
            feed.inflight_seq = feed.seq
            feed.inflight_jpeg = jpeg
            feed.inflight_small = small
            try:
                await self.channel.default_exchange.publish(
                    aio_pika.Message(body=jpeg, headers={"seq": feed.seq}),
                    routing_key=broker.frames_queue(feed.session_id),
                )
                job = json.dumps({"session": feed.session_id, "classes": [feed.room.target]}).encode()
                await self.channel.default_exchange.publish(
                    aio_pika.Message(body=job, reply_to=self.reply_name),
                    routing_key=broker.JOBS_QUEUE,
                )
            except Exception:
                log.exception("frame publish failed")
                feed.inflight = False
            else:
                next_scan = time.monotonic() + SCAN_INTERVAL

    async def on_reply(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with message.process(requeue=False):
            try:
                payload = json.loads(message.body)
            except Exception:
                log.exception("bad reply")
                return
            feed = self.by_session.get(payload.get("session", ""))
            if feed is None or feed.closed:
                return
            if payload.get("kind") == "nsfw":
                await self.on_nsfw(feed, payload)
            else:
                await self.on_yolo(feed, payload)

    async def on_yolo(self, feed: Feed, payload: dict) -> None:
        seq = int(payload.get("seq") or 0)
        if seq != feed.inflight_seq:
            return
        feed.inflight = False
        if feed.inflight_small is not None:
            feed.scan.note_scanned(feed.inflight_small)
        if feed.room.over:
            feed.frame_event.set()
            return
        action = feed.scan.on_detection(bool(payload.get("hit")))
        feed.frame_event.set()
        if action == "win":
            feed.room.over = True
            feed.room.inference = False
            await self.finish_win(feed, payload)

    async def on_nsfw(self, feed: Feed, payload: dict) -> None:
        seq = int(payload.get("seq") or 0)
        if seq != feed.nsfw_seq:
            return
        feed.nsfw_inflight = False
        if feed.room.over:
            return
        if feed.scan.on_nsfw(bool(payload.get("nsfw"))):
            feed.room.over = True
            feed.room.inference = False
            feed.reported = True
            try:
                await self.matchup.ReportNsfw(
                    matchup_pb2.PlayerGameRequest(game_id=feed.room.game_id, user_id=feed.user_id)
                )
            except Exception:
                log.exception("nsfw report failed")
            await self.remove_participant(feed.room.game_id, feed.user_id)
            await feed.shutdown()

    async def finish_win(self, feed: Feed, payload: dict) -> None:
        mask = payload.get("mask") or []
        frame = feed.inflight_jpeg
        outline = picture.outline_document(payload.get("cls") or feed.room.target, float(payload.get("conf") or 0), mask)
        frame_key = f"victory_frames/{feed.room.game_id}.jpg"
        outline_key = f"victory_outlines/{feed.room.game_id}.json"
        await asyncio.to_thread(
            self.minio.put_object,
            MINIO_BUCKET,
            frame_key,
            io.BytesIO(frame),
            len(frame),
            content_type="image/jpeg",
        )
        await asyncio.to_thread(
            self.minio.put_object,
            MINIO_BUCKET,
            outline_key,
            io.BytesIO(outline),
            len(outline),
            content_type="application/json",
        )
        try:
            await self.matchup.ReportWin(
                matchup_pb2.ReportWinRequest(
                    game_id=feed.room.game_id,
                    user_id=feed.user_id,
                    frame_key=frame_key,
                    outline_key=outline_key,
                )
            )
        except Exception:
            log.exception("win report failed for %s", feed.room.game_id)

    async def drop(self, feed: Feed) -> None:
        if feed.reported or feed.closed:
            return
        feed.reported = True
        try:
            await self.matchup.ReportDisconnect(
                matchup_pb2.PlayerGameRequest(game_id=feed.room.game_id, user_id=feed.user_id)
            )
        except Exception:
            log.exception("disconnect report failed")
        self.by_session.pop(feed.session_id, None)
        await feed.shutdown()

    async def remove_participant(self, game_id: str, user_id: str) -> None:
        client = api.LiveKitAPI(LIVEKIT_URL, LIVEKIT_KEY, LIVEKIT_SECRET)
        try:
            await client.room.remove_participant(api.RoomParticipantIdentity(room=game_id, identity=user_id))
        except Exception:
            log.exception("could not remove %s from %s", user_id, game_id)
        finally:
            await client.aclose()

    async def delete_room(self, game_id: str) -> None:
        client = api.LiveKitAPI(LIVEKIT_URL, LIVEKIT_KEY, LIVEKIT_SECRET)
        try:
            await client.room.delete_room(api.DeleteRoomRequest(room=game_id))
        except Exception:
            log.exception("could not delete room %s", game_id)
        finally:
            await client.aclose()

    async def shutdown_room(self, room: Room) -> None:
        if room.closing:
            return
        room.closing = True
        room.over = True
        room.inference = False
        self.rooms.pop(room.game_id, None)
        self.locks.pop(room.game_id, None)
        for feed in list(room.feeds.values()):
            feed.reported = True
            self.by_session.pop(feed.session_id, None)
            await feed.shutdown()
        if room.rtc is not None:
            try:
                await room.rtc.disconnect()
            except Exception:
                log.exception("scanner disconnect failed for %s", room.game_id)
        await self.delete_room(room.game_id)

    async def ensure_room(self, game_id: str, target: str, mode: str) -> Room:
        room = self.rooms.get(game_id)
        if room is not None and not room.closing:
            if target:
                room.target = target
            return room
        room = Room(game_id, target, mode)
        self.rooms[game_id] = room
        try:
            await self.connect_scanner(room)
        except Exception:
            self.rooms.pop(game_id, None)
            raise
        return room

    async def ensure_feed(self, room: Room, user_id: str) -> Feed:
        feed = room.feeds.get(user_id)
        if feed is not None and not feed.closed:
            return feed
        feed = Feed(user_id, room)
        room.feeds[user_id] = feed
        self.by_session[feed.session_id] = feed
        await self.channel.declare_queue(
            broker.frames_queue(feed.session_id),
            durable=False,
            arguments=broker.latest_queue_arguments(),
        )
        feed.tasks.append(asyncio.create_task(self.publish(feed)))
        return feed

    async def join(self, body: JoinRequest) -> dict:
        async with self.lock_for(body.game_id):
            room = await self.ensure_room(body.game_id, body.target, body.mode)
            if (
                room.rtc is not None
                and body.user_id in room.rtc.remote_participants
                and body.user_id in room.feeds
                and not room.feeds[body.user_id].closed
            ):
                raise HTTPException(status_code=409, detail="Already connected.")
            await self.ensure_feed(room, body.user_id)
        log.info("session %s", f"{body.game_id}.{body.user_id}")
        return {
            "url": LIVEKIT_PUBLIC_URL,
            "token": token_for(body.user_id, body.game_id, hidden=False, publish=True),
        }

    async def close(self, body: CloseRequest) -> dict:
        room = self.rooms.get(body.game_id)
        if room is None:
            return {"ok": True}
        if body.user_id == "*":
            await self.shutdown_room(room)
            return {"ok": True}
        feed = room.feeds.get(body.user_id)
        if feed is not None:
            feed.reported = True
            self.by_session.pop(feed.session_id, None)
            await self.remove_participant(room.game_id, body.user_id)
            await feed.shutdown()
        if all(item.closed for item in room.feeds.values()):
            await self.shutdown_room(room)
        return {"ok": True}

    async def heartbeat(self) -> None:
        while True:
            try:
                await self.matchup.HeartbeatMedia(
                    matchup_pb2.MediaNode(
                        id=NODE_ID,
                        base_url=BASE_URL,
                        advertise_host="",
                        load=len(self.rooms),
                    )
                )
            except Exception:
                log.exception("heartbeat failed")
            await asyncio.sleep(5)

    async def start(self) -> None:
        if not await asyncio.to_thread(self.minio.bucket_exists, MINIO_BUCKET):
            await asyncio.to_thread(self.minio.make_bucket, MINIO_BUCKET)
        connection = await aio_pika.connect_robust(broker.RABBIT_URL)
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=20)
        await channel.declare_queue(broker.JOBS_QUEUE, durable=False, arguments=broker.jobs_queue_arguments())
        await channel.declare_queue(broker.NSFW_QUEUE, durable=False, arguments=broker.jobs_queue_arguments())
        replies = await channel.declare_queue(exclusive=True, auto_delete=True)
        self.channel = channel
        self.reply_name = replies.name
        await replies.consume(self.on_reply)
        self.matchup = matchup_pb2_grpc.MatchupStub(grpc.aio.insecure_channel(MATCHUP))
        await self.matchup.RegisterMedia(
            matchup_pb2.MediaNode(id=NODE_ID, base_url=BASE_URL, advertise_host="", load=0)
        )
        asyncio.create_task(self.heartbeat())
        log.info("media %s reply %s", NODE_ID, replies.name)


media = MediaApp()
app = FastAPI()


def authorized(request_headers, game_id: str, user_id: str) -> None:
    if not signing.verify(
        game_id,
        user_id,
        request_headers.get("x-exp", ""),
        request_headers.get("x-signature", ""),
    ):
        raise HTTPException(status_code=401, detail="Invalid media signature.")
    if request_headers.get("x-game-id") != game_id or request_headers.get("x-user-id") != user_id:
        raise HTTPException(status_code=401, detail="Invalid media signature.")


@app.on_event("startup")
async def startup() -> None:
    await media.start()


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/internal/join")
async def join(body: JoinRequest, request: Request):
    authorized(request.headers, body.game_id, body.user_id)
    try:
        return await media.join(body)
    except HTTPException:
        raise
    except Exception:
        log.exception("could not join %s", body.game_id)
        raise HTTPException(status_code=503, detail="Could not reach the call server.")


@app.post("/internal/close")
async def close(body: CloseRequest, request: Request):
    authorized(request.headers, body.game_id, body.user_id)
    return await media.close(body)


def main() -> None:
    import uvicorn

    uvicorn.run("services.media:app", host="0.0.0.0", port=8090, reload=False)


if __name__ == "__main__":
    main()
