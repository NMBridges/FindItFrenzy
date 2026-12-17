# The global layer in one container for Railway: account, leaderboard, matchmaking and the
# gateway, plus the built web client. Railway publishes one HTTP port. Nginx listens on $PORT,
# serves the client, and forwards /api/ to the gateway and /internal/ to the gateway's routes
# for cells, which need service tokens. The gRPC services talk on localhost and are not published.
FROM node:22-alpine AS web
WORKDIR /web
COPY src/web/package.json src/web/package-lock.json ./
RUN npm ci
COPY src/web .
RUN npm run build

FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev nginx gettext-base \
 && rm -rf /var/lib/apt/lists/* \
 && rm -f /etc/nginx/sites-enabled/default
COPY docker/requirements-account.txt docker/requirements-leaderboard.txt \
     docker/requirements-matchmaking.txt docker/requirements-gateway.txt docker/
RUN pip install --no-cache-dir \
    -r docker/requirements-account.txt \
    -r docker/requirements-leaderboard.txt \
    -r docker/requirements-matchmaking.txt \
    -r docker/requirements-gateway.txt
COPY proto/account.proto proto/leaderboard.proto proto/matchmaking.proto proto/
COPY src/common src/common
COPY src/global src/global
COPY migrations migrations
COPY docker/global-entrypoint.sh docker/nginx-global.conf.template docker/
# protoc emits top-level imports. Rewrite them so the stubs live in utils.gen.
RUN mkdir -p src/global/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/global/utils/gen --grpc_python_out=src/global/utils/gen \
    proto/account.proto proto/leaderboard.proto proto/matchmaking.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/global/utils/gen/*_pb2_grpc.py \
 && chmod +x docker/global-entrypoint.sh
COPY --from=web /web/dist /usr/share/nginx/html
# The global layer's code first, then the code shared with cells.
ENV PYTHONPATH=/app/src/global:/app/src PYTHONUNBUFFERED=1
CMD ["sh", "/app/docker/global-entrypoint.sh"]
