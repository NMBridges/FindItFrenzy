# Round service. Round records, the countdown and deadline, and the result.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-round.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && python -c "import grpc"
COPY proto/round.proto proto/lobby.proto proto/account.proto proto/leaderboard.proto proto/
COPY hh/__init__.py hh/db.py hh/bus.py hh/broker.py hh/game.py hh/redis.py hh/livekit.py hh/
COPY services/__init__.py services/
COPY services/round services/round
COPY migrations migrations
RUN mkdir -p hh/gen \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/round.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/lobby.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/account.proto \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from hh.gen import \1_pb2 as/' hh/gen/*_pb2_grpc.py \
 && touch hh/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.round"]
