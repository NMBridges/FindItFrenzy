# Public HTTP and WebSocket gateway. Auth, rate limits, and LiveKit join tokens.
# The browser never talks to the gRPC services directly.
FROM python:3.11-slim
WORKDIR /app
COPY docker/requirements-gateway.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/account.proto proto/matchmaking.proto proto/lobby.proto proto/round.proto proto/leaderboard.proto proto/
COPY common/__init__.py common/tokens.py common/bus.py common/broker.py common/store.py common/
COPY services/__init__.py services/gateway.py services/
# protoc emits top-level imports. Rewrite them so the stubs live in common.gen.
RUN mkdir -p common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/account.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/matchmaking.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/lobby.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/round.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' common/gen/*_pb2_grpc.py \
 && touch common/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.gateway"]
