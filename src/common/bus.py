import asyncio
import json
import logging
import os
from collections.abc import Callable

import aio_pika
from aio_pika import ExchangeType, Message

from common.broker import RABBIT_URL

log = logging.getLogger("find_it_frenzy.bus")

EXCHANGE = "game_events"
# Messages that failed DELIVERY_LIMIT times land here for a person to look at.
DEAD_LETTERS = "dead_letters"
DELIVERY_LIMIT = int(os.environ.get("DELIVERY_LIMIT", "5"))
RETRY_DELAY = 1.0
PREFETCH = int(os.environ.get("CONSUMER_PREFETCH", "32"))

_connection = None
_publish_channel = None
_exchange = None
_publish_lock = asyncio.Lock()
_consumers: dict[str, aio_pika.abc.AbstractChannel] = {}


async def connection():
    global _connection
    if _connection is None or _connection.is_closed:
        _connection = await aio_pika.connect_robust(RABBIT_URL)
    return _connection


async def exchange():
    global _publish_channel, _exchange
    async with _publish_lock:
        conn = await connection()
        if _publish_channel is None or _publish_channel.is_closed:
            _publish_channel = await conn.channel()
            _exchange = await _publish_channel.declare_exchange(EXCHANGE, ExchangeType.TOPIC, durable=True)
        return _exchange


def _message(body: dict) -> Message:
    return Message(body=json.dumps(body).encode(), content_type="application/json", delivery_mode=aio_pika.DeliveryMode.PERSISTENT)


async def declare_work_queue(channel, name: str):
    """A replicated queue that gives up on a message after DELIVERY_LIMIT tries and dead-letters it."""
    dead_exchange = await channel.declare_exchange(DEAD_LETTERS, ExchangeType.FANOUT, durable=True)
    dead = await channel.declare_queue(DEAD_LETTERS, durable=True, arguments={"x-queue-type": "quorum"})
    await dead.bind(dead_exchange)
    return await channel.declare_queue(
        name,
        durable=True,
        arguments={
            "x-queue-type": "quorum",
            "x-delivery-limit": DELIVERY_LIMIT,
            "x-dead-letter-exchange": DEAD_LETTERS,
        },
    )


async def drop_queue(name: str) -> None:
    """Deletes a queue left by an older release, which cannot be redeclared with new arguments."""
    conn = await connection()
    channel = await conn.channel()
    try:
        await channel.queue_delete(name)
        log.info("removed queue %s", name)
    except Exception:
        pass
    finally:
        if not channel.is_closed:
            await channel.close()


async def publish(routing_key: str, body: dict) -> None:
    target = await exchange()
    await target.publish(_message(body), routing_key=routing_key)


async def send_to_queue(queue_name: str, body: dict) -> None:
    """Publishes straight to a work queue through the default exchange, declaring it first."""
    conn = await connection()
    channel = await conn.channel(publisher_confirms=True)
    try:
        await declare_work_queue(channel, queue_name)
        await channel.default_exchange.publish(_message(body), routing_key=queue_name)
    finally:
        await channel.close()


def game_body(kind: str, lobby_id, round_id=None, user_id=None, payload=None) -> dict:
    return {
        "kind": kind,
        "lobby_id": str(lobby_id),
        "round_id": str(round_id) if round_id else None,
        "user_id": str(user_id) if user_id else None,
        "payload": payload or {},
    }


async def publish_game(kind: str, lobby_id, round_id=None, user_id=None, payload=None) -> None:
    await publish(f"game.{kind}", game_body(kind, lobby_id, round_id, user_id, payload))


async def publish_user(user_id, kind: str, payload: dict) -> None:
    await publish(
        f"user.{user_id}",
        {"kind": kind, "lobby_id": None, "round_id": None, "user_id": str(user_id), "payload": payload},
    )


async def publish_lobby(lobby_id, kind: str, payload: dict) -> None:
    await publish(
        f"lobby.{lobby_id}",
        {"kind": kind, "lobby_id": str(lobby_id), "round_id": None, "user_id": None, "payload": payload},
    )


class _KeyedLocks:
    """One lock per key, dropped once nobody holds or waits for it."""

    def __init__(self):
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}

    def take(self, key: str) -> asyncio.Lock:
        lock, users = self._locks.get(key, (None, 0))
        if lock is None:
            lock = asyncio.Lock()
        self._locks[key] = (lock, users + 1)
        return lock

    def release(self, key: str) -> None:
        lock, users = self._locks[key]
        if users <= 1:
            del self._locks[key]
        else:
            self._locks[key] = (lock, users - 1)


async def consume(
    queue_name: str,
    handler,
    *,
    bind: str | None = "game.#",
    key: Callable[[dict], str | None] | None = None,
    prefetch: int = PREFETCH,
) -> None:
    """Runs `handler` on each message, up to `prefetch` at once.

    Messages that share a `key` run one at a time in delivery order. A handler that raises
    has its message retried, and after DELIVERY_LIMIT tries the message is dead-lettered.
    """
    conn = await connection()
    channel = await conn.channel()
    await channel.set_qos(prefetch_count=prefetch)
    queue = await declare_work_queue(channel, queue_name)
    if bind:
        topic = await channel.declare_exchange(EXCHANGE, ExchangeType.TOPIC, durable=True)
        await queue.bind(topic, routing_key=bind)
    locks = _KeyedLocks()

    async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            body = json.loads(message.body)
        except ValueError:
            log.error("dropped unreadable message on %s", queue_name)
            await message.reject(requeue=False)
            return
        # Taken before the first await, so messages with one key wait in the order they arrived.
        lock_key = str(key(body) or "") if key else None
        lock = locks.take(lock_key) if lock_key else None
        try:
            if lock is None:
                await handler(body)
            else:
                async with lock:
                    await handler(body)
        except Exception:
            log.exception("handler %s failed", queue_name)
            await asyncio.sleep(RETRY_DELAY)
            await message.nack(requeue=True)
            return
        finally:
            if lock is not None:
                locks.release(lock_key)
        await message.ack()

    await queue.consume(on_message)
    _consumers[queue_name] = channel
    log.info("consuming %s", queue_name)


async def queue_depth(queue_name: str) -> int | None:
    """Messages waiting in a work queue, or None when it does not exist yet."""
    conn = await connection()
    channel = await conn.channel()
    try:
        queue = await channel.declare_queue(queue_name, passive=True)
        return queue.declaration_result.message_count
    except Exception:
        return None
    finally:
        if not channel.is_closed:
            await channel.close()


def consumer(queue_name: str):
    """A health check that fails while the queue has no open consumer channel."""

    async def check() -> None:
        channel = _consumers.get(queue_name)
        if channel is None or channel.is_closed:
            raise RuntimeError(f"no consumer on {queue_name}")

    return check


async def close_watch(stream, pending) -> None:
    # A cancelled RPC is still marked cancelling, so clear that before the cleanup awaits.
    # aclose() raises if it runs while __anext__ is in progress.
    task = asyncio.current_task()
    if task is not None:
        while task.cancelling():
            task.uncancel()
    if pending is not None and not pending.done():
        pending.cancel()
    if pending is not None:
        try:
            await pending
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
    await stream.aclose()


async def watch(routing_keys: list[str], bound: asyncio.Event | None = None):
    """Yields what is published to the keys. `bound` is set once nothing more can be missed."""
    conn = await connection()
    channel = await conn.channel()
    topic = await channel.declare_exchange(EXCHANGE, ExchangeType.TOPIC, durable=True)
    queue = await channel.declare_queue(exclusive=True, auto_delete=True)
    for key in routing_keys:
        await queue.bind(topic, routing_key=key)
    if bound is not None:
        bound.set()
    try:
        async with queue.iterator() as messages:
            async for message in messages:
                async with message.process():
                    yield json.loads(message.body)
    finally:
        await channel.close()
