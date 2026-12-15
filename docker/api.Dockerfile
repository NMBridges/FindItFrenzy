# Web client, gateway, account, leaderboard, round, matchmaking, and lobby.
# Railway publishes one HTTP port. Nginx listens on $PORT, serves the built
# client, and forwards /api/ to the gateway and /livekit to the lobby webhook.
# The gRPC services talk to each other on localhost and are not published.
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web .
RUN npm run build

FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev nginx gettext-base \
 && rm -rf /var/lib/apt/lists/* \
 && rm -f /etc/nginx/sites-enabled/default
COPY docker/requirements-account.txt docker/requirements-leaderboard.txt docker/requirements-round.txt \
     docker/requirements-matchmaking.txt docker/requirements-lobby.txt docker/requirements-gateway.txt docker/
RUN pip install --no-cache-dir \
    -r docker/requirements-account.txt \
    -r docker/requirements-leaderboard.txt \
    -r docker/requirements-round.txt \
    -r docker/requirements-matchmaking.txt \
    -r docker/requirements-lobby.txt \
    -r docker/requirements-gateway.txt
COPY proto proto
COPY common common
COPY services/__init__.py services/account.py services/leaderboard.py services/gateway.py services/
COPY services/matchmaking services/matchmaking
COPY services/lobby services/lobby
COPY services/round services/round
COPY migrations migrations
COPY docker/api-entrypoint.sh docker/nginx-api.conf.template docker/
RUN mkdir -p common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/account.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/leaderboard.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/round.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/matchmaking.proto \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/lobby.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' common/gen/*_pb2_grpc.py \
 && touch common/gen/__init__.py \
 && chmod +x docker/api-entrypoint.sh
COPY --from=web /web/dist /usr/share/nginx/html
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
CMD ["sh", "/app/docker/api-entrypoint.sh"]
