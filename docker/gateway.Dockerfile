# Public HTTP and WebSocket gateway. Auth, rate limits, and LiveKit join tokens.
# The browser never talks to the gRPC services directly.
FROM python:3.11-slim
WORKDIR /app
COPY docker/requirements-gateway.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/account.proto proto/matching.proto proto/lobby.proto proto/round.proto proto/leaderboard.proto proto/
COPY hh/__init__.py hh/tokens.py hh/bus.py hh/broker.py hh/
COPY services/__init__.py services/gateway.py services/
# protoc emits top-level imports. Rewrite them so the stubs live in hh.gen.
RUN mkdir -p hh/gen \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/account.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/matching.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/lobby.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/round.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from hh.gen import \1_pb2 as/' hh/gen/*_pb2_grpc.py \
 && touch hh/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.gateway"]
