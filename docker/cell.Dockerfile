# One cell in one container for Railway: the cell gateway, one lobby worker and one scanner
# worker. Railway publishes one HTTP port. Nginx listens on $PORT and forwards /cell/ (lobby
# sockets and the region ping) and /internal/ (the global layer's calls, which need service
# tokens) to the cell gateway, and /livekit to the lobby's webhook. The cell's Postgres, RabbitMQ
# and LiveKit are separate Railway services in the same project.
# INFERENCE_MODE=modal (the default here) runs the models on Modal and skips torch, ultralytics
# and the NSFW model packages. INFERENCE_MODE=local builds them into the image instead.
FROM python:3.11-slim
WORKDIR /app
# CLIP is a git repository. OpenCV's wheel loads libxcb even in the headless build.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev nginx gettext-base \
    git ca-certificates libxcb1 libglib2.0-0 libgl1 \
 && rm -rf /var/lib/apt/lists/* \
 && rm -f /etc/nginx/sites-enabled/default
COPY docker/requirements-lobby.txt docker/requirements-gateway.txt docker/
COPY requirements-worker.txt requirements-nsfw.txt requirements-sam3.txt ./
ARG INFERENCE_MODE=modal
ARG SEGMENTER=yoloe
RUN pip install --no-cache-dir -r docker/requirements-lobby.txt -r docker/requirements-gateway.txt \
    "numpy>=2" \
    "opencv-python-headless>=4.10,!=4.13.0.90" \
    "aio-pika>=9" "livekit>=1.0" "minio>=7.2" "av>=14" \
    "grpcio>=1.68" "protobuf>=5" "redis>=5" "modal>=0.73.26"
# CPU torch is installed first so CLIP does not pull the default CUDA wheel.
# ultralytics is installed with --no-deps because its metadata requires opencv-python.
RUN if [ "$INFERENCE_MODE" = "modal" ]; then \
      echo "cell image: modal inference, local model packages skipped"; \
    elif [ "$INFERENCE_MODE" = "local" ]; then \
      pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
      && pip install --no-cache-dir -r requirements-worker.txt -r requirements-nsfw.txt \
      && pip install --no-cache-dir --no-deps "ultralytics>=8.4" \
      && if [ "$SEGMENTER" = "sam3" ] || [ "$SEGMENTER" = "florence2" ]; then pip install --no-cache-dir -r requirements-sam3.txt; fi \
      && python -c "import cv2, clip; from ultralytics import YOLOE; YOLOE('yoloe-26x-seg.pt')"; \
    else \
      echo "INFERENCE_MODE must be local or modal, got '$INFERENCE_MODE'" >&2; \
      exit 1; \
    fi
COPY proto/lobby.proto proto/
COPY src/common src/common
COPY src/cell src/cell
COPY migrations migrations
COPY docker/cell-entrypoint.sh docker/nginx-cell.conf.template docker/
# protoc emits top-level imports. Rewrite them so the stubs live in utils.gen.
RUN mkdir -p src/cell/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/cell/utils/gen --grpc_python_out=src/cell/utils/gen proto/lobby.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/cell/utils/gen/*_pb2_grpc.py \
 && chmod +x docker/cell-entrypoint.sh
# The cell's code first, then the code shared with the global layer.
ENV PYTHONPATH=/app/src/cell:/app/src PYTHONUNBUFFERED=1
ENV INFERENCE_MODE=$INFERENCE_MODE
ENV SEGMENTER=$SEGMENTER
CMD ["sh", "/app/docker/cell-entrypoint.sh"]
