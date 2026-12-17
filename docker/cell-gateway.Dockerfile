# A cell's gateway. Players' lobby sockets, checked against JWT_PUBLIC_KEY, a ping for region
# choice, and the /internal routes the global layer calls with service tokens.
FROM python:3.11-slim
WORKDIR /app
COPY docker/requirements-gateway.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY proto/lobby.proto proto/
COPY src/common/bus.py src/common/broker.py src/common/cell.py src/common/edge.py src/common/tokens.py src/common/
COPY src/cell/services/cell_gateway.py src/cell/services/hub.py src/cell/services/
# protoc emits top-level imports. Rewrite them so the stubs live in utils.gen.
RUN mkdir -p src/cell/utils/gen \
 && python -m grpc_tools.protoc -I proto --python_out=src/cell/utils/gen --grpc_python_out=src/cell/utils/gen proto/lobby.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from utils.gen import \1_pb2 as/' src/cell/utils/gen/*_pb2_grpc.py
ENV PYTHONPATH=/app/src/cell:/app/src
EXPOSE 8100
CMD ["python", "-m", "services.cell_gateway"]
