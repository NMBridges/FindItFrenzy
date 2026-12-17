"""Transactional outbox.

`add` writes a message in the caller's transaction, so the message exists exactly when the change
it announces does. `relay` sends what is waiting and deletes each message once it is sent. A message
whose send fails is tried again after RETRY_SECONDS, by whichever process claims it first, so
every receiver has to accept a message more than once.

Routing keys:
- `queue:<name>` goes straight to a RabbitMQ work queue.
- A key passed to `register` goes to that sender, such as an HTTPS call or a LiveKit request.
- Anything else is published on the game_events topic exchange.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

import asyncpg

from common import bus, db

log = logging.getLogger("find_it_frenzy.outbox")

CHANNEL = "outbox"
RETRY_SECONDS = 10
BATCH = 100
# How long the relay sleeps when nothing wakes it.
IDLE_SECONDS = 1.0

_senders: dict[str, Callable[[dict], Awaitable[None]]] = {}
_wake = asyncio.Event()
# Services that share a database each relay only the messages they wrote.
_relay_name = "default"


def configure(name: str) -> None:
    global _relay_name
    _relay_name = name


async def add(conn, routing_key: str, body: dict) -> None:
    """Queues a message. Call inside the transaction that makes the change; it is sent after commit."""
    await conn.execute(
        "INSERT INTO outbox (relay, routing_key, body) VALUES ($1, $2, $3::jsonb)",
        _relay_name,
        routing_key,
        json.dumps(body),
    )
    await conn.execute("SELECT pg_notify($1, $2)", CHANNEL, _relay_name)


def register(routing_key: str, sender: Callable[[dict], Awaitable[None]]) -> None:
    """Sends messages with this key through `sender`, which raises to have the message retried."""
    _senders[routing_key] = sender


async def _send(routing_key: str, body: dict) -> None:
    sender = _senders.get(routing_key)
    if sender is not None:
        await sender(body)
    elif routing_key.startswith("queue:"):
        await bus.send_to_queue(routing_key.removeprefix("queue:"), body)
    else:
        await bus.publish(routing_key, body)


async def deliver_due(pool=None) -> int:
    """Sends one batch of due messages in order. Returns how many were claimed."""
    pool = pool or db.pool()
    async with pool.acquire() as conn:
        # Claiming moves the attempt forward, so another process skips these rows until they are due again.
        rows = await conn.fetch(
            """
            UPDATE outbox
            SET attempted_at = now(), attempts = attempts + 1
            WHERE id IN (
                SELECT id FROM outbox
                WHERE relay = $3 AND attempted_at < now() - $1::int * interval '1 second'
                ORDER BY id
                LIMIT $2
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id, routing_key, body, attempts
            """,
            RETRY_SECONDS,
            BATCH,
            _relay_name,
        )
    rows = sorted(rows, key=lambda row: row["id"])
    sent: list[int] = []
    for index, row in enumerate(rows):
        try:
            await _send(row["routing_key"], json.loads(row["body"]))
        except Exception:
            log.warning(
                "could not send outbox %s %s (attempt %s)",
                row["id"],
                row["routing_key"],
                row["attempts"],
                exc_info=True,
            )
            # Whatever is down is likely down for the rest of the batch too. Hand those back untried,
            # due with the failed one so they are claimed after it again.
            untried = [later["id"] for later in rows[index + 1 :]]
            async with pool.acquire() as conn:
                if sent:
                    await conn.execute("DELETE FROM outbox WHERE id = ANY($1::bigint[])", sent)
                if untried:
                    await conn.execute(
                        "UPDATE outbox SET attempts = attempts - 1 WHERE id = ANY($1::bigint[])",
                        untried,
                    )
            return 0
        sent.append(row["id"])
    if sent:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM outbox WHERE id = ANY($1::bigint[])", sent)
    return len(rows)


def wake() -> None:
    _wake.set()


def _notified(_conn, _pid, _channel, payload: str) -> None:
    if payload == _relay_name:
        _wake.set()


async def _listen(url: str):
    conn = await asyncpg.connect(url)
    await conn.add_listener(CHANNEL, _notified)
    return conn


async def relay(url: str | None = None, pool=None) -> None:
    """Sends outbox messages until cancelled. NOTIFY wakes it as soon as a transaction commits one."""
    url = url or db.database_url()
    listener = None
    while True:
        if listener is None or listener.is_closed():
            try:
                listener = await _listen(url)
            except Exception:
                log.warning("could not listen for outbox messages; polling instead", exc_info=True)
                listener = None
        _wake.clear()
        try:
            claimed = await deliver_due(pool)
        except Exception:
            log.exception("outbox relay failed")
            claimed = 0
        if claimed >= BATCH:
            continue
        try:
            await asyncio.wait_for(_wake.wait(), timeout=IDLE_SECONDS)
        except asyncio.TimeoutError:
            pass


async def backlog(pool=None) -> int:
    pool = pool or db.pool()
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM outbox WHERE relay = $1", _relay_name)
