# Leaderboard service. Ratings and the history of every finished round, which cells send to the
# global API. It marks a round's victory frame to keep once the result arrives.
FROM python:3.11-slim
WORKDIR /app
# Compiler and Postgres headers, used when a dependency has no wheel for this platform.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-leaderboard.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/leaderboard.proto proto/leaderboard.proto
COPY src/common/db.py src/common/game.py src/common/health.py src/common/store.py src/common/
COPY src/global/utils/elo.py src/global/utils/
COPY src/global/services/leaderboard.py src/global/services/
COPY migrations migrations
# protoc emits top-level imports. Rewrite them so the stubs live in utils.gen.
RUN mkdir -p src/global/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/global/utils/gen --grpc_python_out=src/global/utils/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/global/utils/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/src/global:/app/src
CMD ["python", "-m", "services.leaderboard"]
