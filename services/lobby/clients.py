import os

import grpc

from common.gen import round_pb2_grpc

rounds = None


def connect() -> None:
    global rounds
    rounds = round_pb2_grpc.RoundStub(grpc.aio.insecure_channel(os.environ.get("ROUND_GRPC", "127.0.0.1:50055")))
