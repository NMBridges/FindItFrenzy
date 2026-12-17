# One scanner process per node. It subscribes to a room and runs object detection and NSFW.
# INFERENCE_MODE=modal skips torch, torchvision, ultralytics, and the NSFW model packages.
# Those run in the Modal container. Rebuild when switching modes.
FROM python:3.11-slim
WORKDIR /app
# CLIP is a git repository. OpenCV's wheel loads libxcb even in the headless build.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates libxcb1 libglib2.0-0 libgl1 \
 && rm -rf /var/lib/apt/lists/*
COPY requirements-worker.txt requirements-nsfw.txt requirements-sam3.txt ./
ARG INFERENCE_MODE=local
ARG SEGMENTER=yoloe
# Frames, the queue, and the Modal client. Local weights are not part of this layer.
RUN pip install --no-cache-dir \
    "numpy>=2" \
    "opencv-python-headless>=4.10,!=4.13.0.90" \
    "aio-pika>=9" "livekit>=1.0" "minio>=7.2" "av>=14" \
    "grpcio>=1.68" "protobuf>=5" "redis>=5" "modal>=0.73.26"
# CPU torch is installed first so CLIP does not pull the default CUDA wheel.
# ultralytics is installed with --no-deps because its metadata requires opencv-python.
RUN if [ "$INFERENCE_MODE" = "modal" ]; then \
      echo "scanner image: modal inference, local model packages skipped"; \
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
COPY src/common src/common
COPY src/cell/utils/picture.py src/cell/utils/
COPY src/cell/services/scanner src/cell/services/scanner
ENV PYTHONPATH=/app/src/cell:/app/src
ENV INFERENCE_MODE=$INFERENCE_MODE
ENV SEGMENTER=$SEGMENTER
CMD ["python", "-m", "services.scanner.worker"]
