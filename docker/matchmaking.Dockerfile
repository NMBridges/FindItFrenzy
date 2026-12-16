# Matchmaking service. Queue, regional pairing, solo lobbies, the matchmaking event stream,
# and the cell registry: heartbeats, placement and the directory of which cell runs each lobby.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-matchmaking.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/matchmaking.proto proto/
COPY common/db.py common/bus.py common/broker.py common/cell.py common/game.py common/health.py \
     common/outbox.py common/tokens.py common/
COPY global/services/matchmaking global/services/matchmaking
COPY migrations migrations
RUN mkdir -p global/common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=global/common/gen --grpc_python_out=global/common/gen proto/matchmaking.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' global/common/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/global:/app
CMD ["python", "-m", "services.matchmaking"]
