# One scanner process per node. It subscribes to a room and runs object detection and NSFW.
FROM python:3.11-slim
WORKDIR /app
# CLIP is a git repository. OpenCV's wheel loads libxcb even in the headless build.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates libxcb1 libglib2.0-0 libgl1 \
 && rm -rf /var/lib/apt/lists/*
COPY requirements-worker.txt requirements-nsfw.txt ./
# CPU torch is installed first so CLIP does not pull the default CUDA wheel.
# ultralytics is installed with --no-deps because its metadata requires opencv-python.
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements-worker.txt -r requirements-nsfw.txt \
 && pip install --no-cache-dir --no-deps "ultralytics>=8.4" \
 && pip install --no-cache-dir "aio-pika>=9" "livekit>=1.0" "minio>=7.2" "av>=14" "grpcio>=1.68" "protobuf>=5" "redis>=5" "modal>=0.73.26" \
 && python -c "import cv2, clip; from ultralytics import YOLOE; YOLOE('yoloe-26x-seg.pt')"
COPY common common
COPY proto proto
COPY services services
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.scanner.worker"]
