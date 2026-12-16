# Leaderboard service. Ratings and the history of every finished round, which cells send to the
# global API. It marks a round's victory frame to keep once the result arrives.
FROM python:3.11-slim
WORKDIR /app
# Compiler and Postgres headers, used when a dependency has no wheel for this platform.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-leaderboard.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/leaderboard.proto proto/leaderboard.proto
COPY common/db.py common/game.py common/health.py common/store.py common/
COPY global/common/elo.py global/common/
COPY global/services/leaderboard.py global/services/
COPY migrations migrations
# protoc emits top-level imports. Rewrite them so the stubs live in common.gen.
RUN mkdir -p global/common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=global/common/gen --grpc_python_out=global/common/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' global/common/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/global:/app
CMD ["python", "-m", "services.leaderboard"]
