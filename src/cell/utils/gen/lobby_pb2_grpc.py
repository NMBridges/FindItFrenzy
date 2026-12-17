# Mirrors proto/lobby.proto. The Docker images regenerate this file with protoc.
from common.gen._build import stubs
from utils.gen import lobby_pb2

stubs(globals(), lobby_pb2, "Lobby")
