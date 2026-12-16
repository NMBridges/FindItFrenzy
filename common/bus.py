import asyncio
import json
import logging

import aio_pika
from aio_pika import ExchangeType, Message

from common.broker import RABBIT_URL

log = logging.getLogger("find_it_frenzy.bus")

EXCHANGE = "game_events"

_connection = None
_publish_channel = None
_exchange = None
_publish_lock = asyncio.Lock()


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


async def publish(routing_key: str, body: dict) -> None:
    target = await exchange()
    await target.publish(_message(body), routing_key=routing_key)


async def publish_game(kind: str, lobby_id, round_id=None, user_id=None, payload=None) -> None:
    await publish(
        f"game.{kind}",
        {
            "kind": kind,
            "lobby_id": str(lobby_id),
            "round_id": str(round_id) if round_id else None,
            "user_id": str(user_id) if user_id else None,
            "payload": payload or {},
        },
    )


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


async def publish_lobby_user(lobby_id, user_id, kind: str, payload: dict) -> None:
    await publish(
        f"lobby.{lobby_id}.user.{user_id}",
        {"kind": kind, "lobby_id": str(lobby_id), "round_id": None, "user_id": str(user_id), "payload": payload},
    )


async def consume(queue_name: str, handler) -> None:
    conn = await connection()
    channel = await conn.channel()
    await channel.set_qos(prefetch_count=1)
    topic = await channel.declare_exchange(EXCHANGE, ExchangeType.TOPIC, durable=True)
    queue = await channel.declare_queue(queue_name, durable=True)
    await queue.bind(topic, routing_key="game.#")

    async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
        try:
            body = json.loads(message.body)
            await handler(body)
        except Exception:
            log.exception("handler %s failed", queue_name)
        await message.ack()

    await queue.consume(on_message)
    log.info("consuming %s", queue_name)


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
