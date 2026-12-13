# Leaderboard service. Account ratings only. Matchup is the only caller of ApplyResult.
FROM python:3.11-slim
WORKDIR /app
# Compiler and Postgres headers, used when a dependency has no wheel for this platform.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-leaderboard.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/leaderboard.proto proto/leaderboard.proto
COPY hh/__init__.py hh/db.py hh/elo.py hh/
COPY services/__init__.py services/leaderboard.py services/
COPY migrations migrations
# protoc emits top-level imports. Rewrite them so the stubs live in hh.gen.
RUN mkdir -p hh/gen \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from hh.gen import \1_pb2 as/' hh/gen/*_pb2_grpc.py \
 && touch hh/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.leaderboard"]
