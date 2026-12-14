import asyncio
import logging
import time
import uuid

from hh.redis import client

log = logging.getLogger("find_it_frenzy.observe")

KEY = "scan:latency"
WINDOW = 15 * 60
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
