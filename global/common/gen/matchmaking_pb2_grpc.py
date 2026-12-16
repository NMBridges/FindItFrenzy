# Mirrors proto/matchmaking.proto. The Docker images regenerate this file with protoc.
from common.gen import matchmaking_pb2
from common.gen._build import stubs

stubs(globals(), matchmaking_pb2, "Matchmaking")
