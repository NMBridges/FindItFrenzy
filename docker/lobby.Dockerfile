# Lobby service, one per cell. Call membership, rounds, credentials, rematch votes, the LiveKit
# webhook, and the cell's heartbeat. Results go to the global API through the outbox.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-lobby.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/lobby.proto proto/
COPY src/common/db.py src/common/bus.py src/common/broker.py src/common/cell.py src/common/game.py \
     src/common/health.py src/common/outbox.py src/common/tokens.py src/common/
COPY src/cell/utils/livekit.py src/cell/utils/llm.py src/cell/utils/
COPY src/cell/services/lobby src/cell/services/lobby
COPY migrations migrations
RUN mkdir -p src/cell/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/cell/utils/gen --grpc_python_out=src/cell/utils/gen proto/lobby.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/cell/utils/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/src/cell:/app/src
CMD ["python", "-m", "services.lobby"]
