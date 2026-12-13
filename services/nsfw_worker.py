import io
import json
import logging
import time

import cv2
import numpy as np
import pika
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForImageClassification

from hh import broker

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("find_it_frenzy.nsfw_worker")

MODEL_ID = "Falconsai/nsfw_image_detection"


def load_model():
    processor = AutoImageProcessor.from_pretrained(MODEL_ID)
    model = AutoModelForImageClassification.from_pretrained(MODEL_ID)
    model.eval()
    device = "cpu"
    if torch.cuda.is_available():
        device = "cuda"
    elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        device = "mps"
    model.to(device)
    labels = {index: name.lower() for index, name in model.config.id2label.items()}
    log.info("nsfw model ready on %s", device)
    return model, processor, device, labels


def flagged(model, processor, device, labels, payload: bytes) -> bool:
    decoded = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
    if decoded is None or not decoded.size:
        image = Image.open(io.BytesIO(payload)).convert("RGB")
    else:
        image = Image.fromarray(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB))
    inputs = processor(images=image, return_tensors="pt")
    inputs = {name: tensor.to(device) for name, tensor in inputs.items()}
    with torch.no_grad():
        probs = torch.softmax(model(**inputs).logits, dim=-1)[0]
    nsfw_score = 0.0
    normal_score = 0.0
    for index, score in enumerate(probs.tolist()):
        name = labels.get(index, "")
        if name == "nsfw":
            nsfw_score = score
        elif name == "normal":
            normal_score = score
    return nsfw_score > normal_score


def serve(model, processor, device, labels) -> None:
    params = pika.URLParameters(broker.RABBIT_URL)
    params.heartbeat = 600
    params.blocked_connection_timeout = 600
    connection = pika.BlockingConnection(params)
    channel = connection.channel()
    channel.queue_declare(queue=broker.NSFW_QUEUE, durable=False, arguments=broker.jobs_queue_arguments())
    channel.basic_qos(prefetch_count=1)
    pending = []

    def on_job(_ch, method, props, body):
        pending.append((method.delivery_tag, body, props))

    channel.basic_consume(queue=broker.NSFW_QUEUE, on_message_callback=on_job, auto_ack=False)
    log.info("waiting for nsfw frames")
    try:
        while True:
            connection.process_data_events(time_limit=1)
            while pending:
                tag, body, props = pending.pop(0)
                try:
                    headers = props.headers or {}
                    session_id = str(headers.get("session") or "")
                    seq = int(headers.get("seq") or 0)
                    nsfw = flagged(model, processor, device, labels, body) if body else False
                    if props.reply_to:
                        reply = {"kind": "nsfw", "session": session_id, "seq": seq, "nsfw": nsfw}
                        channel.basic_publish(exchange="", routing_key=props.reply_to, body=json.dumps(reply).encode())
                except Exception:
                    log.exception("nsfw job failed")
                try:
                    channel.basic_ack(tag)
                except Exception:
                    log.exception("could not ack nsfw job")
    finally:
        try:
            connection.close()
        except Exception:
            pass


def main() -> None:
    model, processor, device, labels = load_model()
    while True:
        try:
            serve(model, processor, device, labels)
        except KeyboardInterrupt:
            raise
        except Exception:
            log.exception("nsfw worker disconnected, retrying")
            time.sleep(1)


if __name__ == "__main__":
    main()
