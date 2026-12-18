"""Calls the lobby makes outside its database, sent by the outbox relay and retried until they succeed.

LiveKit calls stay in the cell. Results, violations and closed lobbies go to the global layer,
which accepts each of them more than once.
"""

import logging
from collections.abc import Awaitable, Callable

from common import bus, cell, outbox
from utils.livekit import rooms

log = logging.getLogger("find_it_frenzy.lobby")

RESULTS = "results"
FRAME_STORED = "frame_stored"
VIOLATION = "violation"
LOBBY_CLOSED = "lobby_closed"


async def _admit(body: dict) -> None:
    await rooms.admit(body["room"], body["identity"])


async def _remove(body: dict) -> None:
    await rooms.remove(body["room"], body["identity"])


async def _delete(body: dict) -> None:
    await rooms.delete(body["room"])


async def _metadata(body: dict) -> None:
    await rooms.metadata(body["room"], body["metadata"])


def _unless_refused(send: Callable[[dict], Awaitable[None]]):
    """Drops a message the global layer refuses outright, such as a violation for an unknown user."""

    async def sender(body: dict) -> None:
        try:
            await send(body)
        except cell.CallFailed as exc:
            if not exc.permanent:
                raise
            log.error("global layer refused %s: %s", body, exc)

    return sender


async def _violation(body: dict) -> None:
    await cell.to_global("POST", "/internal/violations", body)


async def _results(body: dict) -> None:
    from services.lobby.handler import handle

    answer = await cell.to_global("POST", "/internal/results", body)
    ratings = answer.get("ratings") or {}
    if ratings:
        # Recorded here rather than queued, so a failure sends the result again and gets the same ratings back.
        await handle(
            bus.game_body("ratings_applied", body["lobby_id"], round_id=body["round_id"], payload={"ratings": ratings})
        )


async def _frame_stored(body: dict) -> None:
    await cell.to_global("POST", f"/internal/rounds/{body['round_id']}/frame", {})


async def _lobby_closed(body: dict) -> None:
    await cell.to_global("POST", f"/internal/lobbies/{body['lobby_id']}/closed", {"cell_id": cell.CELL_ID})


def register() -> None:
    outbox.register("livekit.admit", _admit)
    outbox.register("livekit.remove", _remove)
    outbox.register("livekit.delete", _delete)
    outbox.register("livekit.metadata", _metadata)
    outbox.register(VIOLATION, _unless_refused(_violation))
    outbox.register(RESULTS, _unless_refused(_results))
    outbox.register(FRAME_STORED, _unless_refused(_frame_stored))
    outbox.register(LOBBY_CLOSED, _unless_refused(_lobby_closed))
