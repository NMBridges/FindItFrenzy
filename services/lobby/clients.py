import os

import grpc

from common.gen import account_pb2_grpc

account = None


def connect() -> None:
    global account
    account = account_pb2_grpc.AccountStub(grpc.aio.insecure_channel(os.environ.get("ACCOUNT_GRPC", "127.0.0.1:50051")))
