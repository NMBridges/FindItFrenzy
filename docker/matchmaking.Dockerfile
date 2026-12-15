# Matchmaking service. Queue, pairing, solo lobbies, and the matchmaking event stream.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-matchmaking.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/matchmaking.proto proto/lobby.proto proto/
COPY common/__init__.py common/db.py common/bus.py common/broker.py common/game.py common/
COPY services/__init__.py services/
COPY services/matchmaking services/matchmaking
COPY migrations migrations
RUN mkdir -p common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/matchmaking.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/lobby.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' common/gen/*_pb2_grpc.py \
 && touch common/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.matchmaking"]
