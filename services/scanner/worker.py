import asyncio
import io
import json
import logging
import os

import aio_pika
import cv2
import grpc
import numpy as np
from livekit import rtc
from minio import Minio

from hh import broker, picture
from hh.gen import matchup_pb2, matchup_pb2_grpc
from services.scanner.model import FrameModel, ScanHit, ScanSession
from services.scanner.nsfw import NSFWModel
from services.scanner.object import ObjectModel

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logging.getLogger("livekit").setLevel(logging.ERROR)
log = logging.getLogger("find_it_frenzy.scanner")

MATCHUP = os.environ.get("MATCHUP_GRPC", "127.0.0.1:50052")
MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000")
MINIO_ACCESS = os.environ.get("MINIO_ACCESS_KEY", "house")
MINIO_SECRET = os.environ.get("MINIO_SECRET_KEY", "househunt-secret")
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "finditfrenzy")
MINIO_SECURE = os.environ.get("MINIO_SECURE", "0") == "1"
MEDIUM = rtc.VideoQuality.VIDEO_QUALITY_MEDIUM


def prefer_medium(publication: rtc.RemoteTrackPublication) -> None:
    if publication.kind != rtc.TrackKind.KIND_VIDEO:
        return
    try:
        publication.set_video_quality(MEDIUM)
    except ValueError:
        pass


class Scanner:
    def __init__(self, models: list[FrameModel], matchup, store: Minio):
        self.models = models
        self.matchup = matchup
        self.store = store

    async def run_room(self, job: dict) -> None:
        players = {str(user_id) for user_id in job["players"]}
        lobby_id = str(job["lobby_id"])
        round_id = str(job["round_id"])
        target = str(job.get("target") or "")
        secret = str(job["secret"])
        room = rtc.Room()
        live = asyncio.Event()
        done = asyncio.Event()
        reporting = asyncio.Lock()
        tasks: list[asyncio.Task] = []
        started: set[str] = set()
        errors: list[BaseException] = []

        @room.on("disconnected")
        def on_disconnected(*_args):
            done.set()

        @room.on("room_metadata_changed")
        def on_metadata(_old, new):
            if new == "live":
                live.set()

        @room.on("track_published")
        def on_published(publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant):
            self.watch(
                room, participant, publication, players, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
            )

        @room.on("track_subscribed")
        def on_subscribed(track: rtc.Track, publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant):
            if track.kind != rtc.TrackKind.KIND_VIDEO or participant.identity not in players:
                return
            prefer_medium(publication)
            self.read_track(
                participant.identity, track, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
            )

        await room.connect(job["url"], job["token"], options=rtc.RoomOptions(auto_subscribe=False))
        if room.metadata == "live":
            live.set()
        for participant in list(room.remote_participants.values()):
            for publication in participant.track_publications.values():
                self.watch(
                    room, participant, publication, players, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
                )
        log.info("scanner in %s round %s", lobby_id, round_id)
        try:
            await done.wait()
        finally:
            for task in tasks:
                task.cancel()
            try:
                await room.disconnect()
            except Exception:
                pass
        if errors:
            raise errors[0]

    def watch(self, room, participant, publication, players, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors) -> None:
        if participant.identity not in players or publication.kind != rtc.TrackKind.KIND_VIDEO:
            return
        prefer_medium(publication)
        if not publication.subscribed:
            publication.set_subscribed(True)
        self.read_track(
            participant.identity, publication.track, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
        )

    def read_track(self, user_id, track, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors) -> None:
        if track is None or track.kind != rtc.TrackKind.KIND_VIDEO or user_id in started:
            return
        started.add(user_id)
        tasks.append(
            asyncio.create_task(
                self.recv(user_id, track, lobby_id, round_id, target, secret, live, done, reporting, errors)
            )
        )

    async def recv(self, user_id, track, lobby_id, round_id, target, secret, live, done, reporting, errors) -> None:
        session = ScanSession(lobby_id, round_id, user_id, target)
        stream = rtc.VideoStream(track, format=rtc.VideoBufferType.RGB24)
        try:
            async for event in stream:
                if done.is_set():
                    return
                if not live.is_set():
                    continue
                frame = event.frame
                try:
                    rgb = np.frombuffer(frame.data, dtype=np.uint8).reshape((frame.height, frame.width, 3))
                    image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                except ValueError:
                    log.warning("unexpected frame from %s", session.key)
                    continue
                for model in self.models:
                    hit = await asyncio.to_thread(model.scan_frame, session, image)
                    if hit is None or done.is_set():
                        continue
                    async with reporting:
                        if done.is_set():
                            return
                        if await self.report(hit, image, session, secret):
                            done.set()
                            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("video track failed for %s", session.key)
            errors.append(exc)
            done.set()
        finally:
            await stream.aclose()

    async def report(self, hit: ScanHit, image, session: ScanSession, secret: str) -> bool:
        if hit.kind == "win":
            jpeg = await asyncio.to_thread(picture.encode_jpeg, image)
            outline = picture.outline_document(hit.cls or session.target, hit.conf, hit.mask)
            frame_key = f"victory_frames/{session.lobby_id}/{session.round_id}.jpg"
            outline_key = f"victory_outlines/{session.lobby_id}/{session.round_id}.json"
            await asyncio.to_thread(
                self.store.put_object,
                MINIO_BUCKET,
                frame_key,
                io.BytesIO(jpeg),
                len(jpeg),
                content_type="image/jpeg",
            )
            await asyncio.to_thread(
                self.store.put_object,
                MINIO_BUCKET,
                outline_key,
                io.BytesIO(outline),
                len(outline),
                content_type="application/json",
            )
            await self.matchup.ReportWin(
                matchup_pb2.ReportWinRequest(
                    round_id=session.round_id,
                    user_id=session.user_id,
                    frame_key=frame_key,
                    outline_key=outline_key,
                    secret=secret,
                )
            )
            log.info("win %s/%s by %s", session.lobby_id, session.round_id, session.user_id)
            return True
        if hit.kind == "kick":
            event = await self.matchup.ReportNsfw(
                matchup_pb2.ReportNsfwRequest(round_id=session.round_id, user_id=session.user_id, secret=secret)
            )
            log.info("nsfw %s/%s by %s", session.lobby_id, session.round_id, session.user_id)
            try:
                body = json.loads(event.payload_json or "{}")
            except json.JSONDecodeError:
                return True
            return bool(body.get("ended", True))
        return False


async def serve(models: list[FrameModel], store: Minio) -> None:
    matchup = matchup_pb2_grpc.MatchupStub(grpc.aio.insecure_channel(MATCHUP))
    scanner = Scanner(models, matchup, store)
    connection = await aio_pika.connect_robust(broker.RABBIT_URL)
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=4)
    queue = await channel.declare_queue(broker.SCAN_QUEUE, durable=False)

    async def on_job(message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            job = json.loads(message.body)
        except Exception:
            log.exception("bad scan job")
            await message.ack()
            return
        try:
            await scanner.run_room(job)
            await message.ack()
        except Exception:
            log.exception("scan failed for %s", job.get("round_id"))
            await asyncio.sleep(1)
            await message.nack(requeue=True)

    await queue.consume(on_job)
    log.info("waiting for scan jobs")
    await asyncio.Future()


def main() -> None:
    store = Minio(MINIO_ENDPOINT, access_key=MINIO_ACCESS, secret_key=MINIO_SECRET, secure=MINIO_SECURE)
    if not store.bucket_exists(MINIO_BUCKET):
        store.make_bucket(MINIO_BUCKET)
    models: list[FrameModel] = [ObjectModel(), NSFWModel()]
    asyncio.run(serve(models, store))


if __name__ == "__main__":
    main()
