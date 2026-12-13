# NSFW worker. Competing consumer on nsfw_jobs, separate from the object worker.
# The CPU wheel index keeps the image free of a CUDA runtime. A GPU deploy replaces that index.
FROM python:3.11-slim
WORKDIR /app
# OpenCV's wheel loads libxcb even in the headless build.
RUN apt-get update && apt-get install -y --no-install-recommends libxcb1 libglib2.0-0 libgl1 \
 && rm -rf /var/lib/apt/lists/*
COPY requirements-nsfw.txt .
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements-nsfw.txt \
 && python -c "import cv2"
COPY hh/__init__.py hh/broker.py hh/
COPY services/__init__.py services/nsfw_worker.py services/
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.nsfw_worker"]
