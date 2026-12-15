import os
from pathlib import Path

import asyncpg

_pool: asyncpg.Pool | None = None
_MIGRATION_LOCK = 867530901


def database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://house:house@127.0.0.1:5432/househunt")


async def init_pool() -> asyncpg.Pool:
    global _pool
    if _pool is not None:
        return _pool
    last = None
    for _ in range(30):
        try:
            _pool = await asyncpg.create_pool(database_url(), min_size=1, max_size=5)
            break
        except Exception as exc:
            last = exc
            await _sleep()
    if _pool is None:
        raise RuntimeError(f"postgres unavailable: {last}")
    directory = Path(__file__).resolve().parent.parent / "migrations"
    async with _pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _MIGRATION_LOCK)
            for sql_path in sorted(directory.glob("*.sql")):
                await conn.execute(sql_path.read_text())
    return _pool


async def _sleep() -> None:
    import asyncio

    await asyncio.sleep(1)


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool is not ready")
    return _pool
