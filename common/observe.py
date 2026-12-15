import asyncio
import logging
import time
import uuid

from common.redis import client

log = logging.getLogger("find_it_frenzy.observe")

KEY = "scan:latency"
WINDOW = 15 * 60
PRESENCE = "presence:connections"
PRESENCE_TTL = 30
_pending: set[asyncio.Task] = set()


def note_scan_latency(milliseconds: float) -> None:
    task = asyncio.create_task(_record(milliseconds))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def _record(milliseconds: float) -> None:
    try:
        now = time.time()
        member = f"{now:.6f}:{milliseconds:.3f}:{uuid.uuid4().hex[:8]}"
        redis = client()
        await redis.zadd(KEY, {member: now})
        await redis.zremrangebyscore(KEY, 0, now - WINDOW)
    except Exception:
        log.exception("could not record scan latency")


async def touch_presence(user_id: str, connection_id: str) -> None:
    try:
        now = time.time()
        redis = client()
        await redis.zadd(PRESENCE, {f"{user_id}:{connection_id}": now})
        await redis.zremrangebyscore(PRESENCE, 0, now - PRESENCE_TTL)
    except Exception:
        log.exception("could not record presence")


async def drop_presence(user_id: str, connection_id: str) -> None:
    try:
        await client().zrem(PRESENCE, f"{user_id}:{connection_id}")
    except Exception:
        log.exception("could not drop presence")


async def online_user_ids() -> set[str]:
    now = time.time()
    redis = client()
    await redis.zremrangebyscore(PRESENCE, 0, now - PRESENCE_TTL)
    rows = await redis.zrangebyscore(PRESENCE, now - PRESENCE_TTL, "+inf")
    return {str(row).split(":", 1)[0] for row in rows}


async def in_room_user_ids() -> set[str]:
    redis = client()
    users: set[str] = set()
    async for key in redis.scan_iter(match="lobby:*:call", count=100):
        users.update(await redis.smembers(key))
    return users


async def scan_latencies() -> list[tuple[float, float]]:
    now = time.time()
    redis = client()
    await redis.zremrangebyscore(KEY, 0, now - WINDOW)
    rows = await redis.zrangebyscore(KEY, now - WINDOW, now, withscores=True)
    points = []
    for row, score in rows:
        parts = str(row).split(":")
        if len(parts) < 2:
            continue
        try:
            points.append((float(score), float(parts[1])))
        except ValueError:
            continue
    return points
