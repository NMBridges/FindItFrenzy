"""Container healthchecks that mean more than an open port.

A service runs `beat(name, *checks)` in the background. While every check passes it touches
/tmp/health-{name}. `python -m common.health name` exits nonzero once that file is stale,
so a process whose database or queue consumer is gone reports unhealthy and gets restarted.
"""

import asyncio
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger("find_it_frenzy.health")

INTERVAL = 5
STALE = 30


def _path(name: str) -> Path:
    return Path(os.environ.get("HEALTH_DIR", "/tmp")) / f"health-{name}"


async def beat(name: str, *checks) -> None:
    path = _path(name)
    while True:
        try:
            for check in checks:
                await asyncio.wait_for(check(), timeout=INTERVAL)
            path.touch()
        except Exception:
            log.warning("%s is unhealthy", name, exc_info=True)
        await asyncio.sleep(INTERVAL)


def database(pool):
    async def check() -> None:
        async with pool().acquire() as conn:
            await conn.fetchval("SELECT 1")

    return check


def healthy(name: str) -> bool:
    try:
        return time.time() - _path(name).stat().st_mtime < STALE
    except FileNotFoundError:
        return False


if __name__ == "__main__":
    sys.exit(0 if all(healthy(name) for name in sys.argv[1:]) else 1)
