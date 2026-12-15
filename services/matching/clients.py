import os

import grpc

from common.gen import lobby_pb2_grpc

lobby = None


def connect() -> None:
    global lobby
    lobby = lobby_pb2_grpc.LobbyStub(grpc.aio.insecure_channel(os.environ.get("LOBBY_GRPC", "127.0.0.1:50054")))
