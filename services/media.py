import asyncio
import io
import json
import logging
import os
import random
import uuid

import aio_pika
import grpc
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaRelay
from aiortc.mediastreams import MediaStreamError
from fastapi import FastAPI, HTTPException, Request
from minio import Minio
from pydantic import BaseModel

from hh import broker, picture, signing
from hh.gen import matchup_pb2, matchup_pb2_grpc
from hh.scan import ScanState

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.media")

DIFF_THRESHOLD = float(os.environ.get("FRAME_DIFF_THRESHOLD", "8"))
ADVERTISE = os.environ.get("MEDIA_ADVERTISE_HOST", "")
NODE_ID = os.environ.get("MEDIA_NODE_ID", uuid.uuid4().hex[:8])
BASE_URL = os.environ.get("MEDIA_BASE_URL", "http://127.0.0.1:8090")
MATCHUP = os.environ.get("MATCHUP_GRPC", "127.0.0.1:50052")
MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000")
MINIO_ACCESS = os.environ.get("MINIO_ACCESS_KEY", "house")
MINIO_SECRET = os.environ.get("MINIO_SECRET_KEY", "househunt-secret")
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "finditfrenzy")
MINIO_SECURE = os.environ.get("MINIO_SECURE", "0") == "1"
COUNTDOWN_SECONDS = 3

relay = MediaRelay()


def install_udp_range() -> None:
    low = int(os.environ.get("MEDIA_UDP_MIN", "0") or 0)
    high = int(os.environ.get("MEDIA_UDP_MAX", "0") or 0)
    if not low or high < low:
        return
    loop = asyncio.get_running_loop()
    original = loop.create_datagram_endpoint
    cursor = {"port": low}
    span = high - low + 1

    async def create(protocol_factory, local_addr=None, **kwargs):
        if local_addr is not None and local_addr[1] == 0:
            last = None
            for _ in range(span):
                port = cursor["port"]
                cursor["port"] = low + (port - low + 1) % span
                try:
                    return await original(protocol_factory, local_addr=(local_addr[0], port), **kwargs)
                except OSError as exc:
                    last = exc
            raise last
        return await original(protocol_factory, local_addr=local_addr, **kwargs)

    loop.create_datagram_endpoint = create


async def wait_ice(pc: RTCPeerConnection) -> None:
    if pc.iceGatheringState == "complete":
        return
    done = asyncio.get_running_loop().create_future()

    @pc.on("icegatheringstatechange")
    def on_change():
        if pc.iceGatheringState == "complete" and not done.done():
            done.set_result(None)

    if pc.iceGatheringState == "complete":
        return
    try:
        await asyncio.wait_for(done, timeout=4)
    except asyncio.TimeoutError:
        log.warning("ICE gathering timed out")


class SdpRequest(BaseModel):
    sdp: str
    type: str
    game_id: str
    user_id: str
    target: str = ""
    mode: str = "match"


class CloseRequest(BaseModel):
    game_id: str
    user_id: str = "*"


class Peer:
    def __init__(self, user_id: str, pc: RTCPeerConnection, room: "Room"):
        self.user_id = user_id
        self.pc = pc
        self.room = room
        self.session_id = f"{room.game_id}.{user_id}"
        self.video = None
        self.audio = None
        self.relayed: set[str] = set()
        self.answered = False
        self.renegotiating = False
        self.dirty = False
        self.scan = ScanState()
        self.tasks: list[asyncio.Task] = []
        self.closed = False
        self.reported = False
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
        try:
            await self.pc.close()
        except Exception:
            log.exception("could not close peer %s", self.user_id)


class Room:
    def __init__(self, game_id: str, target: str, mode: str):
        self.game_id = game_id
        self.target = target
        self.mode = mode
        self.peers: dict[str, Peer] = {}
        self.inference = False
        self.started = False
        self.over = False

    def connected_peers(self) -> int:
        return sum(
            1
            for peer in self.peers.values()
            if not peer.closed and peer.pc.connectionState == "connected"
        )

    def ready(self) -> bool:
        needed = 1 if self.mode == "solo" else 2
        return self.connected_peers() >= needed

    def other(self, peer: Peer) -> Peer | None:
        for candidate in self.peers.values():
            if candidate is not peer and not candidate.closed:
                return candidate
        return None


class MediaApp:
    def __init__(self):
        self.rooms: dict[str, Room] = {}
        self.by_session: dict[str, Peer] = {}
        self.channel = None
        self.reply_name = ""
        self.matchup = None
        self.minio = Minio(MINIO_ENDPOINT, access_key=MINIO_ACCESS, secret_key=MINIO_SECRET, secure=MINIO_SECURE)

    def add_remote_tracks(self, peer: Peer) -> bool:
        other = peer.room.other(peer)
        if other is None:
            return False
        added = False
        for track in (other.video, other.audio):
            if track is None or track.id in peer.relayed:
                continue
            peer.pc.addTrack(relay.subscribe(track))
            peer.relayed.add(track.id)
            added = True
        return added

    async def renegotiate(self, peer: Peer) -> None:
        if peer.closed or not peer.answered:
            return
        if peer.renegotiating or peer.pc.signalingState != "stable":
            peer.dirty = True
            return
        peer.renegotiating = True
        peer.dirty = False
        try:
            if not self.add_remote_tracks(peer):
                return
            offer = await peer.pc.createOffer()
            await peer.pc.setLocalDescription(offer)
            await wait_ice(peer.pc)
            payload = json.dumps(
                {
                    "game_id": peer.room.game_id,
                    "sdp": picture.advertise(peer.pc.localDescription.sdp, ADVERTISE),
                    "sdp_type": peer.pc.localDescription.type,
                }
            )
            await self.matchup.PublishToUser(
                matchup_pb2.PublishRequest(user_id=peer.user_id, type="renegotiate", payload_json=payload)
            )
        except Exception:
            log.exception("renegotiate failed for %s", peer.user_id)
        finally:
            peer.renegotiating = False
            if peer.dirty and not peer.closed:
                asyncio.create_task(self.renegotiate(peer))

    def bind(self, peer: Peer) -> None:
        @peer.pc.on("track")
        def on_track(track):
            if peer.closed:
                return
            if track.kind == "video":
                peer.video = track
                peer.tasks.append(asyncio.create_task(self.recv(peer, track)))
                peer.tasks.append(asyncio.create_task(self.publish(peer)))
            elif track.kind == "audio":
                peer.audio = track
            other = peer.room.other(peer)
            if other and other.answered:
                asyncio.create_task(self.renegotiate(other))

        @peer.pc.on("connectionstatechange")
        def on_state():
            log.info("peer %s %s", peer.user_id, peer.pc.connectionState)
            if peer.pc.connectionState == "connected":
                asyncio.create_task(self.maybe_start(peer.room))
            if peer.pc.connectionState in ("failed", "closed"):
                asyncio.create_task(self.drop(peer))

    async def announce_countdown(self, room: Room) -> None:
        payload = json.dumps({"game_id": room.game_id, "seconds": COUNTDOWN_SECONDS})
        for peer in list(room.peers.values()):
            if peer.closed:
                continue
            try:
                await self.matchup.PublishToUser(
                    matchup_pb2.PublishRequest(user_id=peer.user_id, type="countdown", payload_json=payload)
                )
            except Exception:
                log.exception("could not announce countdown for %s", room.game_id)

    async def maybe_start(self, room: Room) -> None:
        if room.started or room.over or not room.ready():
            return
        room.started = True
        await self.announce_countdown(room)
        await asyncio.sleep(COUNTDOWN_SECONDS)
        if room.over:
            room.started = False
            return
        peer = next((item for item in room.peers.values() if not item.closed), None)
        if peer is None:
            room.started = False
            return
        try:
            await self.matchup.StartClock(
                matchup_pb2.PlayerGameRequest(game_id=room.game_id, user_id=peer.user_id)
            )
        except Exception:
            log.exception("could not start %s", room.game_id)
            room.started = False
            return
        room.inference = True
        for item in room.peers.values():
            if not item.closed:
                item.frame_event.set()
        log.info("game %s started", room.game_id)

    async def recv(self, peer: Peer, track) -> None:
        try:
            while not peer.closed:
                frame = await track.recv()
                image = frame.to_ndarray(format="bgr24")
                peer.latest = image
                peer.frame_event.set()
                self.schedule_nsfw(peer, image)
        except MediaStreamError:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("video track failed")
        if not peer.closed:
            asyncio.create_task(self.drop(peer))

    def schedule_nsfw(self, peer: Peer, image) -> None:
        if not peer.room.inference or peer.nsfw_inflight or peer.scan.kicked or peer.scan.won:
            return
        if random.random() >= peer.scan.nsfw_rate:
            return
        peer.nsfw_inflight = True
        peer.nsfw_seq += 1
        asyncio.create_task(self.send_nsfw(peer, image, peer.nsfw_seq))

    async def send_nsfw(self, peer: Peer, image, seq: int) -> None:
        try:
            jpeg = await asyncio.to_thread(picture.encode_jpeg, image)
            if not jpeg or peer.closed:
                peer.nsfw_inflight = False
                return
            await self.channel.default_exchange.publish(
                aio_pika.Message(
                    body=jpeg,
                    headers={"seq": seq, "session": peer.session_id},
                    reply_to=self.reply_name,
                ),
                routing_key=broker.NSFW_QUEUE,
            )
        except Exception:
            log.exception("nsfw publish failed")
            peer.nsfw_inflight = False

    async def publish(self, peer: Peer) -> None:
        while not peer.closed:
            await peer.frame_event.wait()
            if peer.closed:
                return
            if not peer.room.inference:
                peer.frame_event.clear()
                continue
            if peer.inflight:
                await asyncio.sleep(0.05)
                continue
            peer.frame_event.clear()
            frame = peer.latest
            if frame is None:
                continue
            small = await asyncio.to_thread(picture.downscale, frame)
            if not peer.scan.should_scan(small, DIFF_THRESHOLD):
                continue
            jpeg = await asyncio.to_thread(picture.encode_jpeg, frame)
            if peer.closed or not jpeg:
                continue
            if peer.frame_event.is_set() and not peer.scan.confirming:
                continue
            peer.seq += 1
            peer.inflight = True
            peer.inflight_seq = peer.seq
            peer.inflight_jpeg = jpeg
            peer.inflight_small = small
            try:
                await self.channel.default_exchange.publish(
                    aio_pika.Message(body=jpeg, headers={"seq": peer.seq}),
                    routing_key=broker.frames_queue(peer.session_id),
                )
                job = json.dumps({"session": peer.session_id, "classes": [peer.room.target]}).encode()
                await self.channel.default_exchange.publish(
                    aio_pika.Message(body=job, reply_to=self.reply_name),
                    routing_key=broker.JOBS_QUEUE,
                )
            except Exception:
                log.exception("frame publish failed")
                peer.inflight = False

    async def on_reply(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with message.process(requeue=False):
            try:
                payload = json.loads(message.body)
            except Exception:
                log.exception("bad reply")
                return
            peer = self.by_session.get(payload.get("session", ""))
            if peer is None or peer.closed:
                return
            if payload.get("kind") == "nsfw":
                await self.on_nsfw(peer, payload)
            else:
                await self.on_yolo(peer, payload)

    async def on_yolo(self, peer: Peer, payload: dict) -> None:
        seq = int(payload.get("seq") or 0)
        if seq != peer.inflight_seq:
            return
        peer.inflight = False
        if peer.inflight_small is not None:
            peer.scan.note_scanned(peer.inflight_small)
        if peer.room.over:
            peer.frame_event.set()
            return
        action = peer.scan.on_detection(bool(payload.get("hit")))
        peer.frame_event.set()
        if action == "win":
            peer.room.over = True
            peer.room.inference = False
            await self.finish_win(peer, payload)

    async def on_nsfw(self, peer: Peer, payload: dict) -> None:
        seq = int(payload.get("seq") or 0)
        if seq != peer.nsfw_seq:
            return
        peer.nsfw_inflight = False
        if peer.room.over:
            return
        if peer.scan.on_nsfw(bool(payload.get("nsfw"))):
            peer.room.over = True
            peer.room.inference = False
            peer.reported = True
            try:
                await self.matchup.ReportNsfw(
                    matchup_pb2.PlayerGameRequest(game_id=peer.room.game_id, user_id=peer.user_id)
                )
            except Exception:
                log.exception("nsfw report failed")
            await peer.shutdown()

    async def finish_win(self, peer: Peer, payload: dict) -> None:
        mask = payload.get("mask") or []
        frame = peer.inflight_jpeg
        outline = picture.outline_document(payload.get("cls") or peer.room.target, float(payload.get("conf") or 0), mask)
        frame_key = f"victory_frames/{peer.room.game_id}.jpg"
        outline_key = f"victory_outlines/{peer.room.game_id}.json"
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
                    game_id=peer.room.game_id,
                    user_id=peer.user_id,
                    frame_key=frame_key,
                    outline_key=outline_key,
                )
            )
        except Exception:
            log.exception("win report failed for %s", peer.room.game_id)

    async def drop(self, peer: Peer) -> None:
        if peer.reported or peer.closed:
            return
        peer.reported = True
        try:
            await self.matchup.ReportDisconnect(
                matchup_pb2.PlayerGameRequest(game_id=peer.room.game_id, user_id=peer.user_id)
            )
        except Exception:
            log.exception("disconnect report failed")
        await peer.shutdown()

    async def offer(self, body: SdpRequest) -> dict:
        room = self.rooms.get(body.game_id)
        if room is None:
            room = Room(body.game_id, body.target, body.mode)
            self.rooms[body.game_id] = room
        elif body.target:
            room.target = body.target
        existing = room.peers.get(body.user_id)
        if existing and existing.pc.connectionState in ("connecting", "connected") and not existing.closed:
            raise HTTPException(status_code=409, detail="Already connected.")
        if existing:
            existing.reported = True
            await existing.shutdown()
        pc = RTCPeerConnection()
        peer = Peer(body.user_id, pc, room)
        room.peers[body.user_id] = peer
        self.by_session[peer.session_id] = peer
        await self.channel.declare_queue(
            broker.frames_queue(peer.session_id),
            durable=False,
            arguments=broker.latest_queue_arguments(),
        )
        self.bind(peer)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=body.sdp, type=body.type))
        self.add_remote_tracks(peer)
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await wait_ice(pc)
        peer.answered = True
        other = room.other(peer)
        if other and other.answered and (peer.video or peer.audio):
            asyncio.create_task(self.renegotiate(other))
        log.info("session %s", peer.session_id)
        return {"sdp": picture.advertise(pc.localDescription.sdp, ADVERTISE), "type": pc.localDescription.type}

    async def answer(self, body: SdpRequest) -> dict:
        room = self.rooms.get(body.game_id)
        peer = None if room is None else room.peers.get(body.user_id)
        if peer is None or peer.closed:
            raise HTTPException(status_code=404, detail="No session for that player.")
        await peer.pc.setRemoteDescription(RTCSessionDescription(sdp=body.sdp, type=body.type))
        peer.renegotiating = False
        if peer.dirty:
            asyncio.create_task(self.renegotiate(peer))
        return {"ok": True}

    async def close(self, body: CloseRequest) -> dict:
        room = self.rooms.get(body.game_id)
        if room is None:
            return {"ok": True}
        if body.user_id == "*":
            peers = list(room.peers.values())
            self.rooms.pop(body.game_id, None)
        else:
            peer = room.peers.get(body.user_id)
            peers = [peer] if peer else []
        for peer in peers:
            if peer is None:
                continue
            peer.reported = True
            self.by_session.pop(peer.session_id, None)
            await peer.shutdown()
        if body.user_id != "*" and room.peers.get(body.user_id) and room.peers[body.user_id].closed:
            pass
        return {"ok": True}

    async def heartbeat(self) -> None:
        while True:
            try:
                await self.matchup.HeartbeatMedia(
                    matchup_pb2.MediaNode(
                        id=NODE_ID,
                        base_url=BASE_URL,
                        advertise_host=ADVERTISE,
                        load=len(self.rooms),
                    )
                )
            except Exception:
                log.exception("heartbeat failed")
            await asyncio.sleep(5)

    async def start(self) -> None:
        install_udp_range()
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
            matchup_pb2.MediaNode(id=NODE_ID, base_url=BASE_URL, advertise_host=ADVERTISE, load=0)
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


@app.post("/internal/offer")
async def offer(body: SdpRequest, request: Request):
    authorized(request.headers, body.game_id, body.user_id)
    if body.type != "offer" or not body.sdp.strip():
        raise HTTPException(status_code=400, detail="Expected an SDP offer.")
    return await media.offer(body)


@app.post("/internal/answer")
async def answer(body: SdpRequest, request: Request):
    authorized(request.headers, body.game_id, body.user_id)
    if body.type != "answer" or not body.sdp.strip():
        raise HTTPException(status_code=400, detail="Expected an SDP answer.")
    return await media.answer(body)


@app.post("/internal/close")
async def close(body: CloseRequest, request: Request):
    authorized(request.headers, body.game_id, body.user_id)
    return await media.close(body)


def main() -> None:
    import uvicorn

    uvicorn.run("services.media:app", host="0.0.0.0", port=8090, reload=False)


if __name__ == "__main__":
    main()
