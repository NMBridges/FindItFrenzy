#!/usr/bin/env bash
# Local dev. Postgres, RabbitMQ, Redis, MinIO, coturn, and LiveKit stay in Docker.
# The app runs on the host, so the next start skips image builds.
# Stop with Ctrl-C. The Docker services keep running.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

lan_ip=$(ipconfig getifaddr en0 || ipconfig getifaddr en1 || echo 127.0.0.1)
export LIVEKIT_NODE_IP="${LIVEKIT_NODE_IP:-$lan_ip}"

# Browsers only allow the camera on https or localhost, so phones on the LAN need https.
if ! command -v mkcert >/dev/null; then
  echo "mkcert is missing: brew install mkcert && mkcert -install" >&2
  exit 1
fi
if [[ "$(cat src/web/certs/hosts 2>/dev/null)" != "$lan_ip" ]]; then
  mkdir -p src/web/certs
  mkcert -cert-file src/web/certs/dev.pem -key-file src/web/certs/dev-key.pem localhost 127.0.0.1 ::1 "$lan_ip"
  echo "$lan_ip" > src/web/certs/hosts
fi

docker compose up -d --wait postgres rabbitmq redis minio coturn livekit

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -r requirements-core.txt -r requirements-media.txt
fi
if [[ ! -d src/web/node_modules ]]; then
  npm install --prefix src/web
fi

export DATABASE_URL="${DATABASE_URL:-postgresql://house:house@127.0.0.1:5432/househunt}"
export RABBIT_URL="${RABBIT_URL:-amqp://guest:guest@127.0.0.1:5673/}"
export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6379/0}"
export JWT_SECRET="${JWT_SECRET:-dev-jwt-secret-must-be-32-bytes!!}"
export DASHBOARD_JWT_SECRET="${DASHBOARD_JWT_SECRET:-dev-dashboard-jwt-secret-32-bytes!!}"
export LIVEKIT_URL="${LIVEKIT_URL:-ws://127.0.0.1:7880}"
export LIVEKIT_PUBLIC_URL="${LIVEKIT_PUBLIC_URL:-wss://${lan_ip}:5173}"
export LIVEKIT_API_KEY="${LIVEKIT_API_KEY:-devkey}"
export LIVEKIT_API_SECRET="${LIVEKIT_API_SECRET:-dev-livekit-secret-dev-livekit-secret}"
export MATCHMAKING_GRPC="${MATCHMAKING_GRPC:-127.0.0.1:50052}"
export LOBBY_GRPC="${LOBBY_GRPC:-127.0.0.1:50054}"
# Phones on the LAN open the page by IP, and the cell gateway checks the socket's origin.
export WEB_ORIGIN="${WEB_ORIGIN:-https://localhost:5173,https://${lan_ip}:5173}"
export SERVICE_SECRET="${SERVICE_SECRET:-dev-service-secret-must-be-32-bytes}"
# One local cell, "local". Vite proxies /cell to its gateway, so CELL_GATEWAY_URL stays empty.
export CELL_GATEWAY_URL="${CELL_GATEWAY_URL:-}"
export CELL_INTERNAL_URL="${CELL_INTERNAL_URL:-http://127.0.0.1:8100}"
export GLOBAL_INTERNAL_URL="${GLOBAL_INTERNAL_URL:-http://127.0.0.1:8000}"
# Victory frame links go through Vite to MinIO, since an https page cannot load plain http.
export STORAGE_PUBLIC_ENDPOINT="${STORAGE_PUBLIC_ENDPOINT:-${lan_ip}:5173}"
export STORAGE_PUBLIC_SECURE="${STORAGE_PUBLIC_SECURE:-1}"
# Each process sees its own layer's code, then the shared code.
export PYTHONPATH="$root/src:$root"
global_path="$root/src/global:$root/src"
cell_path="$root/src/cell:$root/src"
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

PYTHONPATH="$global_path" "$python" -m services.account &
PYTHONPATH="$global_path" "$python" -m services.leaderboard &
PYTHONPATH="$global_path" "$python" -m services.matchmaking &
PYTHONPATH="$cell_path" "$python" -m services.lobby &
PYTHONPATH="$global_path" "$python" -m uvicorn services.gateway:app --host 127.0.0.1 --port 8000 \
  --reload --reload-dir src/global --reload-dir src/common &
PYTHONPATH="$cell_path" "$python" -m uvicorn services.cell_gateway:app --host 127.0.0.1 --port 8100 \
  --reload --reload-dir src/cell --reload-dir src/common &
"$python" -m dashboard &

if [[ -z "${HF_TOKEN:-}" && -f .env ]]; then
  token_line=$(grep -E '^[[:space:]]*(export[[:space:]]+)?HF_TOKEN=' .env | tail -n 1 || true)
  if [[ -n "$token_line" ]]; then
    token_value=${token_line#*=}
    token_value=${token_value#"${token_value%%[![:space:]]*}"}
    token_value=${token_value%"${token_value##*[![:space:]]}"}
    token_value=${token_value#\"}
    token_value=${token_value%\"}
    token_value=${token_value#\'}
    token_value=${token_value%\'}
    export HF_TOKEN="$token_value"
  fi
fi

export INFERENCE_MODE="${INFERENCE_MODE:-local}"
export SEGMENTER="${SEGMENTER:-sam3}"
# 0 skips the NSFW classifier. Set NSFW_ENABLED=1 to turn it back on.
export NSFW_ENABLED="${NSFW_ENABLED:-0}"
inference_mode="$INFERENCE_MODE"
if ! "$python" -c "import modal" >/dev/null 2>&1; then
  echo "installing the modal client into .venv"
  "$python" -m pip install "modal>=0.73.26"
fi
if [[ "$inference_mode" == "local" ]]; then
  if ! "$python" -c "import cv2, ultralytics, clip, transformers" >/dev/null 2>&1; then
    echo "installing the scanner models into .venv"
    "$python" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
    "$python" -m pip install -r requirements-worker.txt -r requirements-nsfw.txt
    "$python" -m pip install --no-deps "ultralytics>=8.4"
  fi
  if [[ "$SEGMENTER" == "sam3" ]] && ! "$python" -c "from transformers import Sam3Model, Sam3Processor" >/dev/null 2>&1; then
    echo "installing SAM3 support into .venv"
    "$python" -m pip install -r requirements-sam3.txt
  fi
  if [[ "$SEGMENTER" == "florence2" ]] && ! "$python" -c "from transformers import Florence2ForConditionalGeneration" >/dev/null 2>&1; then
    echo "installing Florence-2 support into .venv"
    "$python" -m pip install -r requirements-sam3.txt
  fi
elif [[ "$inference_mode" == "modal" ]]; then
  if [[ -z "${MODAL_TOKEN_ID:-}" || -z "${MODAL_TOKEN_SECRET:-}" ]]; then
    echo "INFERENCE_MODE=modal requires MODAL_TOKEN_ID and MODAL_TOKEN_SECRET" >&2
    exit 1
  fi
else
  echo "INFERENCE_MODE must be local or modal" >&2
  exit 1
fi
echo "scanner inference: $inference_mode ($SEGMENTER), nsfw $NSFW_ENABLED"
PYTHONPATH="$cell_path" "$python" -m services.scanner.worker &

npm run dev --prefix src/web -- --host 0.0.0.0 &
# npm run dev --prefix src/web &

echo "find it frenzy dev: https://localhost:5173 (LAN: https://${lan_ip}:5173)"
echo "dashboard: http://127.0.0.1:8090"
wait
