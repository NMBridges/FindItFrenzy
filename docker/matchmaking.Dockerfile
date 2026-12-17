# Matchmaking service. Queue, regional pairing, solo lobbies, the matchmaking event stream,
# and the cell registry: heartbeats, placement and the directory of which cell runs each lobby.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-matchmaking.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/matchmaking.proto proto/
COPY src/common/db.py src/common/bus.py src/common/broker.py src/common/cell.py src/common/game.py \
     src/common/health.py src/common/outbox.py src/common/tokens.py src/common/
COPY src/global/services/matchmaking src/global/services/matchmaking
COPY migrations migrations
RUN mkdir -p src/global/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/global/utils/gen --grpc_python_out=src/global/utils/gen proto/matchmaking.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/global/utils/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/src/global:/app/src
CMD ["python", "-m", "services.matchmaking"]
