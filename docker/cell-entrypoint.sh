#!/bin/sh
# One container: a cell gateway, one lobby worker, one scanner worker and nginx on $PORT.
set -eu

if [ -n "${DATABASE_URL:-}" ]; then
  case "$DATABASE_URL" in
    postgres://*)
      DATABASE_URL="postgresql://${DATABASE_URL#postgres://}"
      export DATABASE_URL
      ;;
  esac
fi

# Railway publishes one port. The cell gateway stays on an internal port so it cannot collide with $PORT.
CELL_GATEWAY_PORT=8100
if [ "${PORT:-8100}" = "$CELL_GATEWAY_PORT" ]; then
  CELL_GATEWAY_PORT=18100
fi
export PORT="${PORT:-8100}"
export CELL_GATEWAY_PORT
# Nginx owns $PORT here, so the lobby's webhook must not fall back to it.
export LIVEKIT_WEBHOOK_PORT="${LIVEKIT_WEBHOOK_PORT:-8092}"
export LIVEKIT_HTTP_URL="${LIVEKIT_HTTP_URL:-http://127.0.0.1:7880}"
export LOBBY_GRPC="${LOBBY_GRPC:-127.0.0.1:50054}"
# Players reach this cell at its public domain. The global layer, in the same Railway project and
# environment, reaches it over the private network, which is plain HTTP to nginx's port.
if [ -n "${RAILWAY_PUBLIC_DOMAIN:-}" ]; then
  export CELL_GATEWAY_URL="${CELL_GATEWAY_URL:-https://$RAILWAY_PUBLIC_DOMAIN}"
fi
if [ -n "${RAILWAY_PRIVATE_DOMAIN:-}" ]; then
  export CELL_INTERNAL_URL="${CELL_INTERNAL_URL:-http://$RAILWAY_PRIVATE_DOMAIN:$PORT}"
fi

envsubst '${PORT} ${CELL_GATEWAY_PORT} ${LIVEKIT_WEBHOOK_PORT} ${LIVEKIT_HTTP_URL}' \
  < /app/docker/nginx-cell.conf.template > /etc/nginx/nginx.conf

pids=""
start() {
  echo "starting $1"
  shift
  "$@" &
  pids="$pids $!"
}

start lobby python -m services.lobby
start cell-gateway python -m uvicorn services.cell_gateway:app --host 127.0.0.1 --port "$CELL_GATEWAY_PORT"
start scanner python -m services.scanner.worker
start nginx nginx -c /etc/nginx/nginx.conf -g "daemon off;"

shutdown() {
  kill $pids 2>/dev/null || true
  wait || true
  exit "$1"
}
trap 'shutdown 0' TERM INT

while :; do
  sleep 1 &
  wait $! || true
  for pid in $pids; do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "process $pid exited; stopping the container"
      shutdown 1
    fi
  done
done
