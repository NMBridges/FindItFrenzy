# Leaderboard service. Account ratings only. Round results arrive on the leaderboard.results queue.
FROM python:3.11-slim
WORKDIR /app
# Compiler and Postgres headers, used when a dependency has no wheel for this platform.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-leaderboard.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/leaderboard.proto proto/leaderboard.proto
COPY common/__init__.py common/db.py common/elo.py common/bus.py common/broker.py common/
COPY services/__init__.py services/leaderboard.py services/
COPY migrations migrations
# protoc emits top-level imports. Rewrite them so the stubs live in common.gen.
RUN mkdir -p common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' common/gen/*_pb2_grpc.py \
 && touch common/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.leaderboard"]
