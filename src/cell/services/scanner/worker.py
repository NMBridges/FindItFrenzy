import asyncio
import json
import logging
import math
import os
import time
from collections.abc import Callable

import cv2
import numpy as np
from livekit import rtc
from minio import Minio

from common import broker, bus, health
from common.game import PLAYER
from common.observe import note_scan_latency
from common.store import Collision, bucket, connect, frame_key, outline_key, put_once
from services.scanner.modal_client import ModalScanner
from services.scanner.nsfw import NSFWModel
from services.scanner.object import ObjectModel
from services.scanner.utils import FrameModel, ScanHit, ScanSession
from utils import picture

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logging.getLogger("livekit").setLevel(logging.ERROR)
log = logging.getLogger("find_it_frenzy.scanner")

MEDIUM = rtc.VideoQuality.VIDEO_QUALITY_MEDIUM
# Rounds one worker reads at once. Set it per machine size from scripts/profile_scanner.py.
# More workers, not a larger prefetch, absorb a backlog: the autoscaler watches the scan queue.
SCAN_PREFETCH = int(os.environ.get("SCAN_PREFETCH", "4"))
UPLOAD_ATTEMPTS = 3
UPLOAD_TIMEOUT = 5.0
# The data channel topic src/web/src/call/session.ts listens on.
TRACE_TOPIC = "scan"
_pending: set[asyncio.Task] = set()


def prefer_medium(publication: rtc.RemoteTrackPublication) -> None:
    if publication.kind != rtc.TrackKind.KIND_VIDEO:
        return
    try:
        publication.set_video_quality(MEDIUM)
    except ValueError:
        pass


class Scanner:
    def __init__(self, models: list[FrameModel], store: Minio, prepare=None):
        self.models = models
        self.store = store
        self.prepare = prepare

    async def run_room(self, job: dict) -> None:
        lobby_id = str(job["lobby_id"])
        if self.prepare is not None:
            log.info("warming modal for round %s", job.get("round_id"))
            await bus.publish_lobby(lobby_id, "warming_engine", {"game_id": lobby_id})
            await asyncio.to_thread(self.prepare)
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
            if _for_this_round(new, round_id):
                live.set()
            elif live.is_set() or _for_another_round(new, round_id):
                done.set()

        @room.on("track_published")
        def on_published(publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant):
            self.watch(
                room, participant, publication, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
            )

        @room.on("participant_metadata_changed")
        def on_admitted(participant: rtc.Participant, _old, _new):
            # Someone who joins mid-round publishes before the lobby admits them.
            if not isinstance(participant, rtc.RemoteParticipant):
                return
            for publication in participant.track_publications.values():
                self.watch(
                    room, participant, publication, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
                )

        @room.on("track_subscribed")
        def on_subscribed(track: rtc.Track, publication: rtc.RemoteTrackPublication, participant: rtc.RemoteParticipant):
            if track.kind != rtc.TrackKind.KIND_VIDEO or participant.metadata != PLAYER:
                return
            prefer_medium(publication)
            self.read_track(
                room, participant.identity, track, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
            )

        try:
            await room.connect(job["url"], job["token"], options=rtc.RoomOptions(auto_subscribe=False))
        except Exception as exc:
            if not _token_rejected(exc):
                raise
            # The same token is refused on every try. Drop the job; a round still waiting
            # gets a new one from the reconciler.
            log.warning("not joining %s round %s: %s", lobby_id, round_id, exc)
            return
        if _for_this_round(room.metadata, round_id):
            live.set()
        elif live.is_set() or _for_another_round(room.metadata, round_id):
            done.set()
        for participant in list(room.remote_participants.values()):
            for publication in participant.track_publications.values():
                self.watch(
                    room, participant, publication, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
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

    def watch(self, room, participant, publication, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors) -> None:
        if participant.metadata != PLAYER or publication.kind != rtc.TrackKind.KIND_VIDEO:
            return
        prefer_medium(publication)
        if not publication.subscribed:
            publication.set_subscribed(True)
        self.read_track(
            room, participant.identity, publication.track, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors
        )

    def read_track(self, room, user_id, track, lobby_id, round_id, target, secret, live, done, reporting, tasks, started, errors) -> None:
        if track is None or track.kind != rtc.TrackKind.KIND_VIDEO or user_id in started:
            return
        started.add(user_id)
        task = asyncio.create_task(
            self.recv(room, user_id, track, lobby_id, round_id, target, secret, live, done, reporting, errors)
        )
        # A track ends when its player leaves. Forget them so the track they return with is read.
        task.add_done_callback(lambda _task: started.discard(user_id))
        tasks.append(task)

    async def recv(self, room, user_id, track, lobby_id, round_id, target, secret, live, done, reporting, errors) -> None:
        session = ScanSession(lobby_id, round_id, user_id, target)
        # One waiting frame. A newer frame replaces it, so a slow scan does not replay the ones in between.
        stream = rtc.VideoStream(track, format=rtc.VideoBufferType.RGB24, capacity=1)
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
                session.scanned = False
                recorded_us = _recorded_us(event)
                if recorded_us > 0:
                    _send_trace(room, session, {"type": "frame", "ts": recorded_us, "round_id": session.round_id})
                noted = False
                for model in self.models:
                    note = await asyncio.to_thread(model.scan_frame, session, image)
                    if note is None or done.is_set():
                        continue
                    if recorded_us > 0:
                        _send_trace(
                            room,
                            session,
                            {
                                "type": "scan",
                                "ts": recorded_us,
                                "round_id": session.round_id,
                                "channel": note.channel,
                                "hit": note.hit,
                            },
                        )
                    if note.terminal is None or done.is_set():
                        continue
                    async with reporting:
                        if not noted:
                            noted = True
                            _note(session, recorded_us)
                        if done.is_set():
                            return
                        if await self.report(note.terminal, image, session, secret):
                            done.set()
                            return
                if not noted:
                    _note(session, recorded_us)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("video track failed for %s", session.key)
            errors.append(exc)
            done.set()
        finally:
            await stream.aclose()

    async def store_victory(self, jpeg: bytes, outline: bytes, session: ScanSession) -> bool:
        """Uploads the winning frame and outline. False when storage stayed down through every try."""
        uploads = (
            (frame_key(session.round_id), jpeg, "image/jpeg"),
            (outline_key(session.round_id), outline, "application/json"),
        )
        for attempt in range(UPLOAD_ATTEMPTS):
            try:
                for key, data, content_type in uploads:
                    await asyncio.to_thread(put_once, self.store, key, data, content_type, session.lobby_id)
                return True
            except Collision:
                log.error("victory frame for %s already belongs to another lobby", session.key)
                return False
            except Exception:
                log.warning("victory upload %s failed for %s", attempt + 1, session.key, exc_info=True)
                await asyncio.sleep(0.5 * (attempt + 1))
        return False

    async def finish_victory(self, jpeg: bytes, outline: bytes, session: ScanSession, secret: str) -> None:
        """Stores the winning picture and tells the lobby, after the round has already ended.

        Ending the round removes this scanner from the call, which cancels the track read.
        The upload has to run on its own task or that cancellation drops the picture.
        """
        try:
            if not await self.store_victory(jpeg, outline, session):
                return
            await bus.publish_game(
                "victory_stored",
                session.lobby_id,
                round_id=session.round_id,
                user_id=session.user_id,
                payload={"secret": secret},
            )
            log.info("victory frame stored for %s/%s", session.lobby_id, session.round_id)
        except Exception:
            log.exception("victory frame for %s was not reported", session.key)

    async def report(self, hit: ScanHit, image, session: ScanSession, secret: str) -> bool:
        if hit.kind == "win":
            jpeg = await asyncio.to_thread(picture.encode_jpeg, image)
            outline = picture.outline_document(hit.cls or session.target, hit.conf, hit.mask)
            # The round ends before the upload. The picture follows in its own event, or not at all
            # when storage stays down. The win counts either way.
            task = asyncio.create_task(self.finish_victory(jpeg, outline, session, secret))
            _pending.add(task)
            task.add_done_callback(_finish_victory)
            await bus.publish_game(
                "object_found",
                session.lobby_id,
                round_id=session.round_id,
                user_id=session.user_id,
                payload={"secret": secret},
            )
            log.info("win %s/%s by %s", session.lobby_id, session.round_id, session.user_id)
            return True
        if hit.kind == "kick":
            await bus.publish_game(
                "nsfw_found",
                session.lobby_id,
                round_id=session.round_id,
                user_id=session.user_id,
                payload={"secret": secret},
            )
            log.info("nsfw %s/%s by %s", session.lobby_id, session.round_id, session.user_id)
            return False
        return False


def _send_trace(room: rtc.Room, session: ScanSession, message: dict) -> None:
    """Sends a trace straight to the player over the call. A lost one only costs a mark on the scan strip."""
    task = asyncio.create_task(
        room.local_participant.publish_data(
            json.dumps(message),
            reliable=False,
            destination_identities=[session.user_id],
            topic=TRACE_TOPIC,
        )
    )
    _pending.add(task)
    task.add_done_callback(_finish_trace)


def _finish_trace(task: asyncio.Task) -> None:
    _pending.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.debug("could not send scan trace: %s", exc)


def _finish_victory(task: asyncio.Task) -> None:
    _pending.discard(task)
    if task.cancelled():
        log.error("victory upload was cancelled")
        return
    exc = task.exception()
    if exc is not None:
        log.error("victory upload failed: %s", exc)


def _for_this_round(metadata: str, round_id: str) -> bool:
    # "live" is the marker from before it named the round.
    return metadata == f"live:{round_id}" or metadata == "live"


def _for_another_round(metadata: str, round_id: str) -> bool:
    return metadata.startswith("live:") and metadata != f"live:{round_id}"


def _token_rejected(exc: BaseException) -> bool:
    """The join token will never be accepted. Retrying the job only warms the model and fails again."""
    text = str(exc).lower()
    return "invalid token" in text or "unauthorized" in text


def _recorded_us(event) -> int:
    metadata = event.metadata
    if metadata is not None and metadata.HasField("user_timestamp"):
        return int(metadata.user_timestamp)
    return 0


def _note(session: ScanSession, recorded_us: int) -> None:
    if not session.scanned or recorded_us <= 0:
        return
    latency_ms = (time.time() * 1_000_000 - recorded_us) / 1000
    if math.isfinite(latency_ms) and 0 <= latency_ms <= 60_000:
        note_scan_latency(latency_ms)


async def serve(models: list[FrameModel], store: Minio, prepare=None) -> None:
    scanner = Scanner(models, store, prepare)

    async def on_job(job: dict) -> None:
        try:
            await scanner.run_room(job)
        except Exception:
            log.exception("scan failed for %s", job.get("round_id"))
            raise

    # Each job holds a room open for a whole round, so this is how many rounds one worker reads at once.
    await bus.consume(broker.SCAN_QUEUE, on_job, bind=None, prefetch=SCAN_PREFETCH)
    asyncio.create_task(health.beat("scanner", bus.consumer(broker.SCAN_QUEUE)))
    log.info("waiting for scan jobs, %s at a time", SCAN_PREFETCH)
    await asyncio.Future()


def nsfw_enabled() -> bool:
    # Unset keeps the classifier on. NSFW_ENABLED=0 (or false/no/off) skips it entirely.
    raw = os.environ.get("NSFW_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def load_models() -> tuple[list[FrameModel], Callable[[], None] | None]:
    mode = os.environ.get("INFERENCE_MODE", "local").strip().lower()
    nsfw = nsfw_enabled()
    if mode == "local":
        from services.scanner.batch import BATCH_WAIT_MS, MAX_BATCH, batch_classify, batch_detect
        from services.scanner.segmenters import build_segmenter, segmenter_name

        # Same window Modal uses, so concurrent tracks share one forward pass per model.
        log.info(
            "scanner inference local segmenter %s, batch %s / %sms, nsfw %s",
            segmenter_name(),
            MAX_BATCH,
            BATCH_WAIT_MS,
            "on" if nsfw else "off",
        )
        models: list[FrameModel] = [ObjectModel(batch_detect(build_segmenter()))]
        if nsfw:
            from services.scanner.engines import NSFWEngine

            models.append(NSFWModel(batch_classify(NSFWEngine())))
        return models, None
    if mode == "modal":
        remote = ModalScanner()
        log.info("scanner inference modal %s.%s, nsfw %s", remote.app_name, remote.class_name, "on" if nsfw else "off")
        models: list[FrameModel] = [ObjectModel(remote.detect)]
        if nsfw:
            models.append(NSFWModel(remote.classify))
        return models, remote.warm
    raise SystemExit(f"INFERENCE_MODE must be 'local' or 'modal', got {mode!r}")


def main() -> None:
    try:
        setup = connect()
        if not setup.bucket_exists(bucket()):
            setup.make_bucket(bucket())
    except Exception:
        # Scanning works without storage. Wins are reported without a frame until it is back.
        log.exception("could not reach storage")
    store = connect(timeout=UPLOAD_TIMEOUT)
    models, prepare = load_models()
    asyncio.run(serve(models, store, prepare))


if __name__ == "__main__":
    main()
