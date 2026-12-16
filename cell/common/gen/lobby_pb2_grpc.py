# Mirrors proto/lobby.proto. The Docker images regenerate this file with protoc.
from common.gen import lobby_pb2
from common.gen._build import stubs

stubs(globals(), lobby_pb2, "Lobby")
