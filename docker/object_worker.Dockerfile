# Object worker. Competing consumer on the jobs queue. Scale this image, not the media node.
# The CPU wheel index keeps the image free of a CUDA runtime. A GPU deploy replaces that index.
FROM python:3.11-slim
WORKDIR /app
# CLIP is a git repository, not a PyPI release.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY requirements-worker.txt .
# CPU torch is installed first so CLIP does not pull the default CUDA wheel.
# ultralytics is installed with --no-deps because its metadata requires opencv-python.
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements-worker.txt \
 && pip install --no-cache-dir --no-deps "ultralytics>=8.4" \
 && python -c "import cv2, clip; from ultralytics import YOLOE; YOLOE('yoloe-26s-seg.pt').set_classes(['object'])"
COPY hh/__init__.py hh/broker.py hh/
COPY services/__init__.py services/object_worker.py services/
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.object_worker"]
