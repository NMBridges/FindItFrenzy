# Global HTTP gateway. Auth, matchmaking, ratings, round history, victory frame links, and the
# /internal routes cells call with service tokens. Lobby sockets go to the cell gateways.
FROM python:3.11-slim
WORKDIR /app
COPY docker/requirements-gateway.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/account.proto proto/matchmaking.proto proto/leaderboard.proto proto/
COPY src/common/cell.py src/common/edge.py src/common/tokens.py src/common/store.py src/common/observe.py \
     src/common/redis.py src/common/
COPY src/global/services/gateway.py src/global/services/
# protoc emits top-level imports. Rewrite them so the stubs live in utils.gen.
RUN mkdir -p src/global/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/global/utils/gen --grpc_python_out=src/global/utils/gen \
    proto/account.proto proto/matchmaking.proto proto/leaderboard.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/global/utils/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/src/global:/app/src
CMD ["python", "-m", "services.gateway"]
