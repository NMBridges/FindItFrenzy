import logging
import uuid

import grpc

from common.gen import round_pb2, round_pb2_grpc
from services.round.round import Round

log = logging.getLogger("find_it_frenzy.round")
_PAGE = 20
_PAGE_MAX = 50


class RoundService(round_pb2_grpc.RoundServicer):
    async def CreateRound(self, request, context):
        try:
            lobby_id = uuid.UUID(request.lobby_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if not request.target:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "A target is required.")
        try:
            rnd = await Round.create(
                lobby_id,
                request.target,
                request.target_article or None,
                request.difficulty or None,
                request.limit_seconds or None,
            )
        except Exception:
            log.exception("could not create a round for %s", request.lobby_id)
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Could not create a round.")
        return await rnd.info()

    async def GetRound(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        rnd = await Round.find(round_id)
        if rnd is None or not await rnd.participated(user_id):
            await context.abort(grpc.StatusCode.NOT_FOUND, "Round not found.")
        return await rnd.info(user_id)

    async def CanViewVictoryImage(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
            user_id = uuid.UUID(request.user_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        rnd = await Round.find(round_id)
        allowed = rnd is not None and await rnd.can_view_victory(user_id)
        return round_pb2.CanViewVictoryImageResponse(allowed=allowed)

    async def ListRounds(self, request, context):
        try:
            user_id = uuid.UUID(request.user_id)
            before_id = uuid.UUID(request.before_id) if request.before_id else None
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if request.mode not in ("", "solo", "duel"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown mode.")
        limit = request.limit if request.limit > 0 else _PAGE
        rounds = await Round.list_for(user_id, before_id, min(limit, _PAGE_MAX), request.mode)
        return round_pb2.RoundList(rounds=rounds)

    async def Resolve(self, request, context):
        try:
            round_id = uuid.UUID(request.round_id)
        except ValueError:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid id.")
        if not request.reason:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "A reason is required.")
        rnd = await Round.find(round_id)
        if rnd is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Round not found.")
        ended = await rnd.resolve(None, request.reason)
        return round_pb2.ResolveResponse(ended=ended)
