# Observability page. Counts from Postgres, LiveKit, and RabbitMQ, and scan latency from Redis.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-dashboard.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY hh/__init__.py hh/db.py hh/redis.py hh/observe.py hh/broker.py hh/
COPY dashboard dashboard
COPY migrations migrations
ENV PYTHONPATH=/app
CMD ["python", "-m", "dashboard"]
