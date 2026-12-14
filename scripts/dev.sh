#!/usr/bin/env bash
# Local dev. Postgres, RabbitMQ, Redis, MinIO, coturn, and LiveKit stay in Docker.
# The app runs on the host, so the next start skips image builds.
# Stop with Ctrl-C. The Docker services keep running.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

docker compose up -d --wait postgres rabbitmq redis minio coturn livekit

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -r requirements-core.txt -r requirements-media.txt
fi
if [[ ! -d web/node_modules ]]; then
  npm install --prefix web
fi

export DATABASE_URL="${DATABASE_URL:-postgresql://house:house@127.0.0.1:5432/househunt}"
export RABBIT_URL="${RABBIT_URL:-amqp://guest:guest@127.0.0.1:5673/}"
export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6379/0}"
export JWT_SECRET="${JWT_SECRET:-dev-jwt-secret}"
export MEDIA_HMAC_SECRET="${MEDIA_HMAC_SECRET:-dev-media-secret}"
export TURN_SECRET="${TURN_SECRET:-dev-turn-secret}"
export TURN_PUBLIC_HOST="${TURN_PUBLIC_HOST:-127.0.0.1}"
export MEDIA_ADVERTISE_HOST="${MEDIA_ADVERTISE_HOST:-127.0.0.1}"
export LIVEKIT_URL="${LIVEKIT_URL:-ws://127.0.0.1:7880}"
export LIVEKIT_PUBLIC_URL="${LIVEKIT_PUBLIC_URL:-ws://127.0.0.1:7880}"
export LIVEKIT_API_KEY="${LIVEKIT_API_KEY:-devkey}"
export LIVEKIT_API_SECRET="${LIVEKIT_API_SECRET:-dev-livekit-secret-dev-livekit-secret}"
export MATCHING_GRPC="${MATCHING_GRPC:-127.0.0.1:50052}"
export LOBBY_GRPC="${LOBBY_GRPC:-127.0.0.1:50054}"
export ROUND_GRPC="${ROUND_GRPC:-127.0.0.1:50055}"
export WEB_ORIGIN="${WEB_ORIGIN:-http://localhost:5173}"
export LLM_STUB_PORT="${LLM_STUB_PORT:-8766}"
export LLM_BASE_URL="${LLM_BASE_URL:-http://127.0.0.1:${LLM_STUB_PORT}}"
export PYTHONPATH="$root"
python=.venv/bin/python
if ! "$python" -c "import livekit.rtc" >/dev/null 2>&1; then
  echo "installing the call client into .venv"
  "$python" -m pip install -r requirements-media.txt
fi

cleanup() {
  trap - EXIT INT TERM
  kill 0 2>/dev/null || true
}
trap cleanup EXIT INT TERM

"$python" -m scripts.llm_stub &
"$python" -m services.account &
"$python" -m services.leaderboard &
"$python" -m services.matching &
"$python" -m services.lobby &
"$python" -m services.round &
"$python" -m uvicorn services.gateway:app --host 127.0.0.1 --port 8000 --reload --reload-dir services --reload-dir hh &

if ! "$python" -c "import cv2, ultralytics, clip, transformers" >/dev/null 2>&1; then
  echo "installing the scanner models into .venv"
  "$python" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
  "$python" -m pip install -r requirements-worker.txt -r requirements-nsfw.txt
  "$python" -m pip install --no-deps "ultralytics>=8.4"
fi
"$python" -m services.scanner.worker &

npm run dev --prefix web &

echo "find it frenzy dev: http://localhost:5173"
wait
