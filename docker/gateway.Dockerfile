# Global HTTP gateway. Auth, matchmaking, ratings, round history, victory frame links, and the
# /internal routes cells call with service tokens. Lobby sockets go to the cell gateways.
FROM python:3.11-slim
WORKDIR /app
COPY docker/requirements-gateway.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/account.proto proto/matchmaking.proto proto/leaderboard.proto proto/
COPY common/cell.py common/edge.py common/tokens.py common/store.py common/observe.py common/redis.py common/
COPY global/services/gateway.py global/services/
# protoc emits top-level imports. Rewrite them so the stubs live in common.gen.
RUN mkdir -p global/common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=global/common/gen --grpc_python_out=global/common/gen \
    proto/account.proto proto/matchmaking.proto proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' global/common/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/global:/app
CMD ["python", "-m", "services.gateway"]
