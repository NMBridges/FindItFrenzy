import json
import logging
import os
import time

import cv2
import numpy as np
import pika
import torch
from ultralytics import YOLOE

from hh import broker

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.object_worker")

DETECTOR = os.environ.get("DETECTOR", "yoloe-26m-seg.pt")
CONFIDENCE = float(os.environ.get("CONFIDENCE", "0.25"))
BATCH = int(os.environ.get("BATCH", "32"))
BATCH_WAIT = float(os.environ.get("BATCH_WAIT", "0.015"))
MASK_EPSILON = 0.004
MASK_POINTS = 64


def outline(points: np.ndarray) -> list:
    if len(points) < 3:
        return []
    contour = np.asarray(points, dtype=np.float32).reshape(-1, 1, 2)
    simplified = cv2.approxPolyDP(contour, MASK_EPSILON, True).reshape(-1, 2)
    if len(simplified) < 3:
        simplified = np.asarray(points, dtype=np.float32)
    if len(simplified) > MASK_POINTS:
        step = int(np.ceil(len(simplified) / MASK_POINTS))
        simplified = simplified[::step]
    return [[round(float(x), 4), round(float(y), 4)] for x, y in simplified]


def cached_embeddings(model, cache: dict[str, torch.Tensor], classes: list[str]) -> torch.Tensor:
    missing = []
    for name in classes:
        if name not in cache and name not in missing:
            missing.append(name)
    if missing:
        # One vector per class. reprta is pointwise, so a slice matches encoding that class alone.
        fresh = model.model.get_text_pe(missing, cache_clip_model=True)
        for index, name in enumerate(missing):
            cache[name] = fresh[:, index : index + 1].detach().cpu().contiguous()
        log.info("encoded %s", ", ".join(missing))
    return torch.cat([cache[name] for name in classes], dim=1)


def use_classes(model, cache: dict[str, torch.Tensor], classes: list[str], active: list[str]) -> None:
    if classes == active:
        return
    model.set_classes(classes, cached_embeddings(model, cache, classes))
    active[:] = classes
    log.info("detecting %s", ", ".join(classes))


def union_classes(groups: list[list[str]]) -> list[str]:
    found = []
    for classes in groups:
        for name in classes:
            if name not in found:
                found.append(name)
    found.sort()
    return found


def empty_detection(classes: list[str], width: int = 0, height: int = 0) -> dict:
    return {
        "hit": False,
        "mask": [],
        "cls": classes[0] if classes else "",
        "conf": 0,
        "w": width,
        "h": height,
    }


def detection_for(result, classes: list[str], width: int, height: int) -> dict:
    allowed = set(classes)
    found = empty_detection(classes, width, height)
    if result is None or result.boxes is None:
        return found
    names = result.names
    segments = result.masks.xyn if result.masks is not None else []
    best = None
    for index, box in enumerate(result.boxes):
        cls_id = int(box.cls[0])
        name = names.get(cls_id, str(cls_id))
        if name not in allowed:
            continue
        confidence = float(box.conf[0])
        if best is not None and confidence <= best["conf"]:
            continue
        mask = outline(segments[index]) if index < len(segments) else []
        best = {
            "hit": True,
            "mask": mask,
            "cls": name,
            "conf": round(confidence, 3),
            "w": width,
            "h": height,
        }
    return best or found


def predict(model, images: list[np.ndarray], device: str):
    options = {"verbose": False, "device": device, "conf": CONFIDENCE}
    if device == "cuda":
        options["quantize"] = 16
    return model.predict(images, **options)


def load_model():
    model = YOLOE(DETECTOR)
    cache: dict[str, torch.Tensor] = {}
    model.set_classes(["object"], cached_embeddings(model, cache, ["object"]))
    blank = np.zeros((64, 64, 3), dtype=np.uint8)
    device = "cpu"
    if torch.cuda.is_available():
        device = "cuda"
    elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        device = "mps"
    try:
        predict(model, [blank], device)
        log.info("%s ready on %s", DETECTOR, device)
    except Exception:
        log.exception("%s warmup failed on %s, using cpu", DETECTOR, device)
        device = "cpu"
        predict(model, [blank], "cpu")
    return model, device, cache


def ack(channel, tag) -> None:
    try:
        channel.basic_ack(tag)
    except Exception:
        log.exception("could not ack %s", tag)


def send(channel, reply_to, session_id, seq, detected) -> None:
    detected["kind"] = "yolo"
    detected["session"] = session_id
    detected["seq"] = seq
    if not reply_to:
        log.error("job for %s had no reply_to", session_id)
        return
    channel.basic_publish(exchange="", routing_key=reply_to, body=json.dumps(detected).encode())


def take_jobs(connection, pending) -> list:
    batch = []
    deadline = None
    while len(batch) < BATCH:
        while pending and len(batch) < BATCH:
            batch.append(pending.pop(0))
            if deadline is None:
                deadline = time.monotonic() + BATCH_WAIT
        if len(batch) >= BATCH:
            break
        if not batch:
            connection.process_data_events(time_limit=1)
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        connection.process_data_events(time_limit=remaining)
    return batch


def run_batch(channel, model, device, cache, active, jobs) -> None:
    ready = []
    for tag, body, reply_to in jobs:
        try:
            job = json.loads(body)
            session_id = str(job["session"])
            classes = [str(name).strip() for name in job.get("classes", []) if str(name).strip()]
            if not classes:
                raise ValueError("job had no classes")
        except Exception:
            log.exception("frame job failed")
            ack(channel, tag)
            continue
        queue = broker.frames_queue(session_id)
        channel.queue_declare(queue=queue, durable=False, arguments=broker.latest_queue_arguments())
        method, properties, jpeg = channel.basic_get(queue, auto_ack=False)
        if method is None:
            ack(channel, tag)
            continue
        seq = 0
        if properties is not None and properties.headers and properties.headers.get("seq") is not None:
            seq = int(properties.headers["seq"])
        image = cv2.imdecode(np.frombuffer(jpeg or b"", dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or not image.size:
            try:
                send(channel, reply_to, session_id, seq, empty_detection(classes))
            except Exception:
                log.exception("inference failed for %s", session_id)
            ack(channel, method.delivery_tag)
            ack(channel, tag)
            continue
        height, width = image.shape[:2]
        ready.append((tag, method.delivery_tag, reply_to, session_id, classes, seq, image, width, height))
    if not ready:
        return
    try:
        use_classes(model, cache, union_classes([item[4] for item in ready]), active)
        results = list(predict(model, [item[6] for item in ready], device))
    except Exception:
        log.exception("batch of %s failed", len(ready))
        results = []
    for index, item in enumerate(ready):
        tag, frame_tag, reply_to, session_id, classes, seq, _image, width, height = item
        try:
            if index < len(results):
                detected = detection_for(results[index], classes, width, height)
            else:
                detected = empty_detection(classes, width, height)
            send(channel, reply_to, session_id, seq, detected)
        except Exception:
            log.exception("inference failed for %s", session_id)
        ack(channel, frame_tag)
        ack(channel, tag)


def serve(model, device, cache) -> None:
    active = ["object"]
    params = pika.URLParameters(broker.RABBIT_URL)
    params.heartbeat = 600
    params.blocked_connection_timeout = 600
    connection = pika.BlockingConnection(params)
    channel = connection.channel()
    channel.queue_declare(queue=broker.JOBS_QUEUE, durable=False, arguments=broker.jobs_queue_arguments())
    channel.basic_qos(prefetch_count=BATCH)
    pending = []

    def on_job(_ch, method, props, body):
        pending.append((method.delivery_tag, body, props.reply_to))

    channel.basic_consume(queue=broker.JOBS_QUEUE, on_message_callback=on_job, auto_ack=False)
    log.info("waiting for frames, batch %s or %.0fms", BATCH, BATCH_WAIT * 1000)
    try:
        while True:
            jobs = take_jobs(connection, pending)
            if jobs:
                run_batch(channel, model, device, cache, active, jobs)
    finally:
        try:
            connection.close()
        except Exception:
            pass


def main() -> None:
    model, device, cache = load_model()
    while True:
        try:
            serve(model, device, cache)
        except KeyboardInterrupt:
            raise
        except Exception:
            log.exception("object worker disconnected, retrying")
            time.sleep(1)


if __name__ == "__main__":
    main()
