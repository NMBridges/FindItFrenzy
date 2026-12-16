#!/bin/sh
# One container: the global layer and nginx on $PORT.
set -eu

if [ -n "${DATABASE_URL:-}" ]; then
  case "$DATABASE_URL" in
    postgres://*)
      DATABASE_URL="postgresql://${DATABASE_URL#postgres://}"
      export DATABASE_URL
      ;;
  esac
fi

# Railway publishes one port. The gateway stays on an internal port so it cannot collide with $PORT.
GATEWAY_PORT=8000
if [ "${PORT:-8000}" = "$GATEWAY_PORT" ]; then
  GATEWAY_PORT=18000
fi
export PORT="${PORT:-8000}"
export GATEWAY_PORT

envsubst '${PORT} ${GATEWAY_PORT}' < /app/docker/nginx-global.conf.template > /etc/nginx/nginx.conf

pids=""
start() {
  echo "starting $1"
  shift
  "$@" &
  pids="$pids $!"
}

start account python -m services.account
start leaderboard python -m services.leaderboard
start matchmaking python -m services.matchmaking
start gateway python -m uvicorn services.gateway:app --host 127.0.0.1 --port "$GATEWAY_PORT"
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
