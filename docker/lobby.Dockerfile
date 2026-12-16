# Lobby service, one per cell. Call membership, rounds, credentials, rematch votes, the LiveKit
# webhook, and the cell's heartbeat. Results go to the global API through the outbox.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-lobby.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/lobby.proto proto/
COPY common/db.py common/bus.py common/broker.py common/cell.py common/game.py common/health.py \
     common/outbox.py common/tokens.py common/
COPY cell/common/livekit.py cell/common/llm.py cell/common/
COPY cell/services/lobby cell/services/lobby
COPY migrations migrations
RUN mkdir -p cell/common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=cell/common/gen --grpc_python_out=cell/common/gen proto/lobby.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' cell/common/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/cell:/app
CMD ["python", "-m", "services.lobby"]
