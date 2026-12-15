# Round service. Round records, the countdown and deadline, and the result.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-round.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/round.proto proto/lobby.proto proto/account.proto proto/leaderboard.proto proto/
COPY common/__init__.py common/db.py common/bus.py common/broker.py common/game.py common/redis.py common/livekit.py common/
COPY services/__init__.py services/
COPY services/round services/round
COPY migrations migrations
RUN mkdir -p common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/round.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/lobby.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/account.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' common/gen/*_pb2_grpc.py \
 && touch common/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.round"]
