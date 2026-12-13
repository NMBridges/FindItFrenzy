# Scanner. Joins each game's LiveKit room, decodes one low video layer, and publishes
# scan jobs. LiveKit forwards the call. This image does not run the models.
FROM python:3.11-slim
WORKDIR /app
COPY requirements-core.txt requirements-media.txt ./
RUN pip install --no-cache-dir -r requirements-media.txt
COPY proto/matchup.proto proto/matchup.proto
COPY hh/__init__.py hh/broker.py hh/picture.py hh/scan.py hh/signing.py hh/
COPY services/__init__.py services/media.py services/
# protoc emits top-level imports. Rewrite them so the stubs live in hh.gen.
RUN mkdir -p hh/gen \
 && python -m grpc_tools.protoc -I proto --python_out=hh/gen --grpc_python_out=hh/gen proto/matchup.proto \
 && sed -i 's/^import \(.*\)_pb2 as/from hh.gen import \1_pb2 as/' hh/gen/*_pb2_grpc.py \
 && touch hh/gen/__init__.py
ENV PYTHONPATH=/app
CMD ["python", "-m", "services.media"]
