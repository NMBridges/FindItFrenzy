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

DETECTOR = os.environ.get("DETECTOR", "yoloe-26s-seg.pt")
CONFIDENCE = float(os.environ.get("CONFIDENCE", "0.25"))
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


def use_classes(model, classes: list[str], active: list[str]) -> None:
    if classes == active:
        return
    model.set_classes(classes)
    active[:] = classes
    log.info("detecting %s", ", ".join(classes))


def detect(model, device: str, classes: list[str], active: list[str], payload: bytes) -> dict:
    image = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
    found = {"hit": False, "mask": [], "cls": classes[0] if classes else "", "conf": 0, "w": 0, "h": 0}
    if image is None or not image.size:
        return found
    height, width = image.shape[:2]
    found["w"] = width
    found["h"] = height
    use_classes(model, classes, active)
    best = None
    results = model.predict(image, verbose=False, device=device, conf=CONFIDENCE)
    for result in results:
        if result.boxes is None:
            continue
        names = result.names
        segments = result.masks.xyn if result.masks is not None else []
        for index, box in enumerate(result.boxes):
            confidence = float(box.conf[0])
            if best is not None and confidence <= best["conf"]:
                continue
            cls_id = int(box.cls[0])
            mask = outline(segments[index]) if index < len(segments) else []
            best = {
                "hit": True,
                "mask": mask,
                "cls": names.get(cls_id, str(cls_id)),
                "conf": round(confidence, 3),
                "w": width,
                "h": height,
            }
    return best or found


def load_model():
    model = YOLOE(DETECTOR)
    model.set_classes(["object"])
    blank = np.zeros((64, 64, 3), dtype=np.uint8)
    device = "cpu"
    if torch.cuda.is_available():
        device = "cuda"
    elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        device = "mps"
    try:
        model.predict(blank, verbose=False, device=device, conf=CONFIDENCE)
        log.info("%s ready on %s", DETECTOR, device)
    except Exception:
        log.exception("%s warmup failed on %s, using cpu", DETECTOR, device)
        device = "cpu"
        model.predict(blank, verbose=False, device="cpu", conf=CONFIDENCE)
    return model, device


def take_frame(channel, model, device, active, session_id, classes, reply_to) -> None:
    queue = broker.frames_queue(session_id)
    channel.queue_declare(queue=queue, durable=False, arguments=broker.latest_queue_arguments())
    method, properties, jpeg = channel.basic_get(queue, auto_ack=False)
    if method is None:
        return
    seq = 0
    if properties is not None and properties.headers and properties.headers.get("seq") is not None:
        seq = int(properties.headers["seq"])
    try:
        detected = detect(model, device, classes, active, jpeg or b"")
        detected["kind"] = "yolo"
        detected["session"] = session_id
        detected["seq"] = seq
        if reply_to:
            channel.basic_publish(exchange="", routing_key=reply_to, body=json.dumps(detected).encode())
        else:
            log.error("job for %s had no reply_to", session_id)
    except Exception:
        log.exception("inference failed for %s", session_id)
    try:
        channel.basic_ack(method.delivery_tag)
    except Exception:
        log.exception("could not ack frame for %s", session_id)


def serve(model, device) -> None:
    active = ["object"]
    params = pika.URLParameters(broker.RABBIT_URL)
    params.heartbeat = 600
    params.blocked_connection_timeout = 600
    connection = pika.BlockingConnection(params)
    channel = connection.channel()
    channel.queue_declare(queue=broker.JOBS_QUEUE, durable=False, arguments=broker.jobs_queue_arguments())
    channel.basic_qos(prefetch_count=1)
    pending = []

    def on_job(_ch, method, props, body):
        pending.append((method.delivery_tag, body, props.reply_to))

    channel.basic_consume(queue=broker.JOBS_QUEUE, on_message_callback=on_job, auto_ack=False)
    log.info("waiting for frames")
    try:
        while True:
            connection.process_data_events(time_limit=1)
            while pending:
                tag, body, reply_to = pending.pop(0)
                try:
                    job = json.loads(body)
                    session_id = str(job["session"])
                    classes = [str(name).strip() for name in job.get("classes", []) if str(name).strip()]
                    if not classes:
                        raise ValueError("job had no classes")
                    take_frame(channel, model, device, active, session_id, classes, reply_to)
                except Exception:
                    log.exception("frame job failed")
                try:
                    channel.basic_ack(tag)
                except Exception:
                    log.exception("could not ack job")
    finally:
        try:
            connection.close()
        except Exception:
            pass


def main() -> None:
    model, device = load_model()
    while True:
        try:
            serve(model, device)
        except KeyboardInterrupt:
            raise
        except Exception:
            log.exception("object worker disconnected, retrying")
            time.sleep(1)


if __name__ == "__main__":
    main()
