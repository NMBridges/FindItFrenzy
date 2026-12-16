"""One Postgres pool per process, for either the global database or a cell's.

The global set (migrations/global) holds accounts, ratings, matchmaking, the cell registry and
round history. The cell set (migrations/cell) holds one cell's lobbies, rounds, events and outbox.
A cell keeps its tables in CELL_SCHEMA, so it can have a database of its own (CELL_DATABASE_URL)
or share the global one in a single deployment.
"""

import asyncio
import hashlib
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
GLOBAL = "global"
CELL = "cell"

_pool: asyncpg.Pool | None = None
_url: str | None = None


def global_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://house:house@127.0.0.1:5432/househunt")


def cell_url() -> str:
    return os.environ.get("CELL_DATABASE_URL", "").strip() or global_url()


def cell_schema() -> str:
    return os.environ.get("CELL_SCHEMA", "cell").strip() or "cell"


def database_url() -> str:
    """The URL the current pool was opened with."""
    if _url is not None:
        return _url
    return global_url()


def _lock_id(name: str) -> int:
    return int.from_bytes(hashlib.sha256(f"migrations:{name}".encode()).digest()[:8], "big", signed=True)


async def _ensure_database(url: str) -> None:
    """Creates the database a URL names when it does not exist yet."""
    try:
        conn = await asyncpg.connect(url)
    except asyncpg.InvalidCatalogNameError:
        parts = urlsplit(url)
        name = parts.path.lstrip("/")
        maintenance = urlunsplit(parts._replace(path="/postgres"))
        conn = await asyncpg.connect(maintenance)
        try:
            await conn.execute(f'CREATE DATABASE "{name}"')
        except asyncpg.DuplicateDatabaseError:
            pass
        finally:
            await conn.close()
        return
    await conn.close()


async def init_pool(
    url: str | None = None,
    migrations: str | Path = GLOBAL,
    schema: str | None = None,
) -> asyncpg.Pool:
    """Connects, then applies every migration in the set. Each one must be safe to run again."""
    global _pool, _url
    if _pool is not None:
        return _pool
    directory = migrations if isinstance(migrations, Path) else MIGRATIONS / migrations
    _url = url or (cell_url() if migrations == CELL else global_url())
    if migrations == CELL and schema is None:
        schema = cell_schema()
    settings = {"search_path": schema} if schema else None
    last = None
    for _ in range(30):
        try:
            await _ensure_database(_url)
            _pool = await asyncpg.create_pool(
                _url,
                min_size=1,
                max_size=int(os.environ.get("DB_POOL_MAX", "20")),
                server_settings=settings,
            )
            break
        except Exception as exc:
            last = exc
            await asyncio.sleep(1)
    if _pool is None:
        raise RuntimeError(f"postgres unavailable: {last}")
    async with _pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _lock_id(f"{directory.name}:{schema or ''}"))
            if schema:
                await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            for sql_path in sorted(directory.glob("*.sql")):
                await conn.execute(sql_path.read_text())
    return _pool


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool is not ready")
    return _pool
