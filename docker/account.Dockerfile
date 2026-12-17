# Account service. Email and password accounts, guest users, refresh tokens, and violations.
FROM python:3.11-slim
WORKDIR /app
# Compiler and Postgres headers, used when a dependency has no wheel for this platform.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-account.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
# Only this service's proto, code, and the shared migration directory.
COPY proto/account.proto proto/account.proto
COPY src/common/db.py src/common/health.py src/common/tokens.py src/common/
COPY src/global/services/account.py src/global/services/
COPY migrations migrations
# protoc emits top-level imports. Rewrite them so the stubs live in utils.gen.
RUN mkdir -p src/global/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/global/utils/gen --grpc_python_out=src/global/utils/gen proto/account.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/global/utils/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/src/global:/app/src
CMD ["python", "-m", "services.account"]
