import os

import grpc

from common.gen import account_pb2_grpc, leaderboard_pb2_grpc, lobby_pb2_grpc

lobby = None
account = None
board = None


def connect() -> None:
    global lobby, account, board
    lobby = lobby_pb2_grpc.LobbyStub(grpc.aio.insecure_channel(os.environ.get("LOBBY_GRPC", "127.0.0.1:50054")))
    account = account_pb2_grpc.AccountStub(grpc.aio.insecure_channel(os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")))
    board = leaderboard_pb2_grpc.LeaderboardStub(grpc.aio.insecure_channel(os.environ.get("LEADERBOARD_GRPC", "127.0.0.1:50053")))
