"""Lobby events for every socket in one gateway process, from a single RabbitMQ queue.

The queue is bound to a lobby's routing keys while at least one socket here watches it, so the
broker sends each event to this process once however many players it serves. Logged events carry
a sequence number. A lobby's feed notices a gap, as happens when the outbox retries a send, and
fills it from the log. Each socket first replays what its player missed, then gets live events,
each once and in order.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

from aio_pika import ExchangeType

from common import bus

log = logging.getLogger("find_it_frenzy.hub")

# A socket this far behind is closed. The browser reconnects and resumes from the log.
BACKLOG = 512
# A lobby stays bound this long after its last socket leaves, so a reconnect finds it ready.
LINGER_SECONDS = 15.0

# (lobby_id, user_id or "" for every player, after_seq) -> (events, the lobby's last seq).
Replay = Callable[[str, str, int], Awaitable[tuple[list[dict], int]]]


class Closed(Exception):
    """The feed stopped. The socket should close so the browser resumes from the log."""


class Subscription:
    def __init__(self, feed: "Feed", user_id: str):
        self.feed = feed
        self.user_id = user_id
        self.queue: asyncio.Queue = asyncio.Queue(BACKLOG + 1)
        # None until the replay arrives. Live events wait in `early` until then.
        self.last: int | None = None
        self.early: list[dict] = []
        self.closed = False

    def offer(self, body: dict) -> None:
        target = body.get("user_id")
        if self.closed or (target and target != self.user_id):
            return
        if self.last is None:
            self.early.append(body)
            return
        self._put(body)

    def start(self, backlog: list[dict], last: int) -> None:
        self.last = 0
        for body in backlog:
            self._put(body)
        self.last = max(self.last, last)
        early, self.early = self.early, []
        for body in early:
            self._put(body)

    def _put(self, body: dict) -> None:
        seq = int(body.get("seq") or 0)
        if seq:
            if seq <= self.last:
                return
            self.last = seq
        if self.queue.qsize() >= BACKLOG:
            log.warning("socket for %s in lobby %s fell behind", self.user_id, self.feed.lobby_id)
            self.end()
            return
        self.queue.put_nowait(body)

    def end(self) -> None:
        if self.closed:
            return
        self.closed = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self) -> dict:
        body = await self.queue.get()
        if body is None:
            raise StopAsyncIteration
        return body


class Feed:
    """One lobby's events in this process, in sequence order."""

    def __init__(self, hub: "Hub", lobby_id: str):
        self.hub = hub
        self.lobby_id = lobby_id
        self.subs: set[Subscription] = set()
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.last = 0
        self.ready = asyncio.Event()
        self.failed = False
        self.linger: asyncio.TimerHandle | None = None
        self.task = asyncio.create_task(self._run())

    def keys(self) -> list[str]:
        return [f"lobby.{self.lobby_id}", f"lobby.{self.lobby_id}.user.*"]

    async def _run(self) -> None:
        try:
            await self.hub.bind(self.keys())
        except Exception:
            log.exception("could not watch lobby %s", self.lobby_id)
            self.failed = True
            self.ready.set()
            self.hub.drop(self)
            return
        self.ready.set()
        while True:
            body = await self.inbox.get()
            try:
                await self._dispatch(body)
            except Exception:
                log.exception("could not deliver an event in lobby %s", self.lobby_id)

    async def _dispatch(self, body: dict) -> None:
        seq = int(body.get("seq") or 0)
        if seq:
            if seq <= self.last:
                return
            if self.last and seq > self.last + 1:
                await self._fill(seq)
            self.last = max(self.last, seq)
        for sub in list(self.subs):
            sub.offer(body)

    async def _fill(self, upto: int) -> None:
        try:
            missed, _last = await self.hub.replay(self.lobby_id, "", self.last)
        except Exception:
            log.warning("could not fill a gap in lobby %s", self.lobby_id, exc_info=True)
            return
        for body in missed:
            seq = int(body.get("seq") or 0)
            if self.last < seq < upto:
                self.last = seq
                for sub in list(self.subs):
                    sub.offer(body)

    def end(self) -> None:
        self.task.cancel()
        if self.linger is not None:
            self.linger.cancel()
        for sub in list(self.subs):
            sub.end()
        self.subs.clear()


class Hub:
    def __init__(self, replay: Replay):
        self.replay = replay
        self.feeds: dict[str, Feed] = {}
        self._channel = None
        self._exchange = None
        self._queue = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        async with self._lock:
            if self._queue is not None and not self._channel.is_closed:
                return self._queue
            conn = await bus.connection()
            if self._on_reconnect not in conn.reconnect_callbacks:
                conn.reconnect_callbacks.add(self._on_reconnect)
            self._channel = await conn.channel()
            self._exchange = await self._channel.declare_exchange(bus.EXCHANGE, ExchangeType.TOPIC, durable=True)
            self._queue = await self._channel.declare_queue(exclusive=True, auto_delete=True)
            await self._queue.consume(self._on_message, no_ack=True)
            for feed in self.feeds.values():
                for key in feed.keys():
                    await self._queue.bind(self._exchange, routing_key=key)
            return self._queue

    def _on_reconnect(self, *_args) -> None:
        # Events published while the connection was down are gone. Every socket resumes from the log.
        log.warning("broker connection restored, resuming every lobby socket")
        for feed in list(self.feeds.values()):
            for sub in list(feed.subs):
                sub.end()

    async def _on_message(self, message) -> None:
        # Runs before any await, so each lobby's inbox keeps the order the broker delivered in.
        try:
            body = json.loads(message.body)
        except ValueError:
            return
        feed = self.feeds.get(str(body.get("lobby_id") or ""))
        if feed is not None:
            feed.inbox.put_nowait(body)

    async def bind(self, keys: list[str]) -> None:
        queue = await self._ensure()
        for key in keys:
            await queue.bind(self._exchange, routing_key=key)

    async def _unbind(self, keys: list[str]) -> None:
        if self._queue is None or self._channel.is_closed:
            return
        for key in keys:
            try:
                await self._queue.unbind(self._exchange, routing_key=key)
            except Exception:
                log.warning("could not unbind %s", key, exc_info=True)

    def drop(self, feed: Feed) -> None:
        if self.feeds.get(feed.lobby_id) is feed:
            del self.feeds[feed.lobby_id]
        feed.end()
        if not feed.failed:
            asyncio.create_task(self._unbind(feed.keys()))

    async def subscribe(self, lobby_id: str, user_id: str, after_seq: int) -> Subscription:
        """Raises what `replay` raises, such as when the player is not a member, or Closed."""
        feed = self.feeds.get(lobby_id)
        if feed is None:
            feed = Feed(self, lobby_id)
            self.feeds[lobby_id] = feed
        if feed.linger is not None:
            feed.linger.cancel()
            feed.linger = None
        sub = Subscription(feed, user_id)
        feed.subs.add(sub)
        try:
            await feed.ready.wait()
            if feed.failed:
                raise Closed()
            # Bound before reading the log, so no event falls between the replay and live delivery.
            backlog, last = await self.replay(lobby_id, user_id, after_seq)
        except BaseException:
            self.leave(sub)
            raise
        if not feed.last:
            feed.last = last
        sub.start(backlog, last)
        return sub

    def leave(self, sub: Subscription) -> None:
        sub.end()
        feed = sub.feed
        feed.subs.discard(sub)
        if feed.subs or self.feeds.get(feed.lobby_id) is not feed:
            return
        if feed.linger is None:
            feed.linger = asyncio.get_running_loop().call_later(LINGER_SECONDS, self._expire, feed)

    def _expire(self, feed: Feed) -> None:
        feed.linger = None
        if not feed.subs:
            self.drop(feed)
