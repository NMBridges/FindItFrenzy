import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aio_pika
from aio_pika.exceptions import ChannelNotFoundEntity
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from livekit import api
from pydantic import BaseModel, Field

from common import db
from common.broker import RABBIT_URL, SCAN_QUEUE
from common.observe import WINDOW, online_user_ids, scan_latencies
from dashboard import auth

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.dashboard")

LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880")
LIVEKIT_KEY = os.environ.get("LIVEKIT_API_KEY", "devkey")
LIVEKIT_SECRET = os.environ.get("LIVEKIT_API_SECRET", "dev-livekit-secret-dev-livekit-secret")
RABBIT_TIMEOUT_SECONDS = 5

BOUNDS = (100, 200, 400, 800, 1500, 3000)
LABELS = ("< 100 ms", "100–200 ms", "200–400 ms", "400–800 ms", "800–1500 ms", "1.5–3 s", "> 3 s")

_rabbit: aio_pika.abc.AbstractConnection | None = None
_rabbit_lock = asyncio.Lock()
_livekit: api.LiveKitAPI | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    auth.secret()
    await db.init_pool()
    yield
    await _drop_rabbit()
    if _livekit is not None:
        await _livekit.aclose()


app = FastAPI(lifespan=lifespan)


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * fraction
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def _buckets(values: list[float]) -> list[dict]:
    counts = [0] * len(LABELS)
    for milliseconds in values:
        placed = False
        for index, bound in enumerate(BOUNDS):
            if milliseconds < bound:
                counts[index] += 1
                placed = True
                break
        if not placed:
            counts[-1] += 1
    return [{"label": label, "count": count} for label, count in zip(LABELS, counts)]


def _round_ms(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 1)


async def _livekit_rooms() -> int | None:
    global _livekit
    try:
        if _livekit is None:
            _livekit = api.LiveKitAPI(LIVEKIT_URL, LIVEKIT_KEY, LIVEKIT_SECRET)
        listing = await _livekit.room.list_rooms(api.ListRoomsRequest())
    except Exception:
        log.exception("could not list livekit rooms")
        return None
    return sum(1 for room in listing.rooms if room.num_participants > 0)


async def _rabbit_connection() -> aio_pika.abc.AbstractConnection:
    global _rabbit
    async with _rabbit_lock:
        if _rabbit is None or _rabbit.is_closed:
            _rabbit = await aio_pika.connect(RABBIT_URL)
        return _rabbit


async def _drop_rabbit() -> None:
    global _rabbit
    connection, _rabbit = _rabbit, None
    if connection is not None:
        try:
            await connection.close()
        except Exception:
            pass


async def _consumer_count() -> int:
    connection = await _rabbit_connection()
    channel = await connection.channel()
    try:
        # A passive declare asks the broker for the queue's live consumer count. It needs no
        # management plugin and no stats, and it fails with a 404 if the queue does not exist.
        queue = await channel.declare_queue(SCAN_QUEUE, passive=True)
        return queue.declaration_result.consumer_count
    finally:
        if not channel.is_closed:
            await channel.close()


async def _scanner_workers() -> int | None:
    try:
        return await asyncio.wait_for(_consumer_count(), RABBIT_TIMEOUT_SECONDS)
    except ChannelNotFoundEntity:
        # Nothing has declared the queue yet, so nothing is consuming it.
        return 0
    except Exception:
        log.exception("could not read scan queue consumers")
        await _drop_rabbit()
        return None


class LoginBody(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


@app.get("/")
async def index(request: Request):
    if await auth.session_user(request) is None:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(Path(__file__).with_name("index.html"))


@app.get("/login")
async def login_page(request: Request):
    if await auth.session_user(request) is not None:
        return RedirectResponse("/", status_code=303)
    return FileResponse(Path(__file__).with_name("login.html"))


@app.post("/api/login")
async def login(body: LoginBody, request: Request, response: Response):
    ip = auth.client_ip(request)
    email = body.email.strip().lower()
    wait = await auth.login_retry_after(ip, email)
    if wait:
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    token = await auth.authenticate(email, body.password)
    if token is None:
        await auth.record_login_failure(ip, email)
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    await auth.clear_email_failures(ip, email)
    response.set_cookie(
        auth.COOKIE,
        token,
        max_age=auth.SESSION_SECONDS,
        httponly=True,
        samesite="strict",
        secure=auth.cookie_secure(),
    )
    return {"token": token, "expires_in": auth.SESSION_SECONDS}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(auth.COOKIE, httponly=True, samesite="strict", secure=auth.cookie_secure())
    return {"ok": True}


@app.get("/api/metrics", dependencies=[Depends(auth.current_user)])
async def metrics(tz: str = Query(default="UTC")):
    try:
        ZoneInfo(tz)
    except ZoneInfoNotFoundError:
        raise HTTPException(status_code=400, detail="Unknown timezone.")
    # Lobbies and rounds live in the cells. The global database has the directory, the history,
    # and what each cell said in its last heartbeat.
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                (SELECT count(*) FROM lobby_directory
                 WHERE created_at >= (date_trunc('day', now() AT TIME ZONE $1) AT TIME ZONE $1)
                ) AS lobbies_created_today,
                (SELECT count(*) FROM round_history
                 WHERE started_at >= (date_trunc('day', now() AT TIME ZONE $1) AT TIME ZONE $1)
                ) AS rounds_played_today,
                (SELECT count(*) FROM lobby_directory WHERE status = 'open') AS lobbies_now,
                (SELECT COALESCE(sum(live_rounds), 0) FROM cells
                 WHERE heartbeat_at > now() - interval '1 minute') AS rounds_now,
                (SELECT COALESCE(sum(participants), 0) FROM cells
                 WHERE heartbeat_at > now() - interval '1 minute') AS in_room
            """,
            tz,
        )
        queued = await conn.fetch("SELECT user_id FROM queue_entries WHERE match_id IS NULL")
    online = await online_user_ids()
    queued_ids = {str(entry["user_id"]) for entry in queued}
    in_room_count = int(row["in_room"])
    points = await scan_latencies()
    samples = [milliseconds for _, milliseconds in points]
    return {
        "tz": tz,
        "lobbies_created_today": row["lobbies_created_today"],
        "rounds_played_today": row["rounds_played_today"],
        "livekit_rooms": await _livekit_rooms(),
        "lobbies_now": row["lobbies_now"],
        "rounds_now": row["rounds_now"],
        "scanner_workers": await _scanner_workers(),
        "active_users": len(online),
        "idle_users": max(0, len(online - queued_ids) - in_room_count),
        "in_room_users": in_room_count,
        "latency": {
            "window_seconds": WINDOW,
            "now": time.time(),
            "count": len(samples),
            "p50_ms": _round_ms(_percentile(samples, 0.50)),
            "p95_ms": _round_ms(_percentile(samples, 0.95)),
            "buckets": _buckets(samples),
            "series": [{"t": round(stamp, 3), "ms": round(milliseconds, 1)} for stamp, milliseconds in points],
        },
    }
