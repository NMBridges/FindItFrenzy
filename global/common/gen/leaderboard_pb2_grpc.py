# Mirrors proto/leaderboard.proto. The Docker images regenerate this file with protoc.
from common.gen import leaderboard_pb2
from common.gen._build import stubs

stubs(globals(), leaderboard_pb2, "Leaderboard")
