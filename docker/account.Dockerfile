# Account service. Email and password accounts, guest users, refresh tokens, and violations.
FROM python:3.11-slim
WORKDIR /app
# Compiler and Postgres headers, used when a dependency has no wheel for this platform.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*
COPY docker/requirements-account.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
# Only this service's proto, code, and the shared migration directory.
COPY proto/account.proto proto/account.proto
COPY common/__init__.py common/db.py common/tokens.py common/
COPY services/__init__.py services/account.py services/
COPY migrations migrations
# protoc emits top-level imports. Rewrite them so the stubs live in common.gen.
RUN mkdir -p common/gen \
 && python -m grpc_tools.protoc -I proto --python_out=common/gen --grpc_python_out=common/gen proto/account.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from common.gen import \1_pb2 as/' common/gen/*_pb2_grpc.py \
 && touch common/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.account"]
