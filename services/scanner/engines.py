from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np

if TYPE_CHECKING:
    import torch

log = logging.getLogger("find_it_frenzy.scanner.object")
nsfw_log = logging.getLogger("find_it_frenzy.scanner.nsfw")

DETECTOR = os.environ.get("DETECTOR", "yoloe-26x-seg.pt")
CONFIDENCE = float(os.environ.get("CONFIDENCE", "0.25"))
NSFW_MODEL_ID = "Falconsai/nsfw_image_detection"
MASK_EPSILON = 0.004
MASK_POINTS = 64


def pick_device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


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
    import torch

    missing = []
    for name in classes:
        if name not in cache and name not in missing:
            missing.append(name)
    if missing:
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


def detection_for(result, classes: list[str]) -> dict:
    allowed = set(classes)
    best = None
    empty = {"hit": False, "mask": [], "cls": classes[0] if classes else "", "conf": 0}
    if result is None or result.boxes is None:
        return empty
    names = result.names
    segments = result.masks.xyn if result.masks is not None else []
    for index, box in enumerate(result.boxes):
        cls_id = int(box.cls[0])
        name = names.get(cls_id, str(cls_id))
        if name not in allowed:
            continue
        confidence = float(box.conf[0])
        if best is not None and confidence <= best["conf"]:
            continue
        mask = outline(segments[index]) if index < len(segments) else []
        best = {"hit": True, "mask": mask, "cls": name, "conf": round(confidence, 3)}
    return best or empty


def predict(model, image: np.ndarray, device: str):
    options = {"verbose": False, "device": device, "conf": CONFIDENCE}
    if device == "cuda":
        options["quantize"] = 16
    return model.predict([image], **options)[0]


class ObjectEngine:
    def __init__(self, weights: str | None = None):
        from ultralytics import YOLOE

        self.model = YOLOE(weights or DETECTOR)
        self.cache: dict[str, torch.Tensor] = {}
        self.active = ["object"]
        self.lock = threading.Lock()
        self.model.set_classes(["object"], cached_embeddings(self.model, self.cache, ["object"]))
        self.device = pick_device()
        blank = np.zeros((64, 64, 3), dtype=np.uint8)
        try:
            predict(self.model, blank, self.device)
            log.info("%s ready on %s", weights or DETECTOR, self.device)
        except Exception:
            log.exception("%s warmup failed on %s, using cpu", weights or DETECTOR, self.device)
            self.device = "cpu"
            predict(self.model, blank, "cpu")

    def detect(self, image: np.ndarray, classes: list[str]) -> dict:
        names = classes or ["object"]
        with self.lock:
            use_classes(self.model, self.cache, names, self.active)
            return detection_for(predict(self.model, image, self.device), names)


class NSFWEngine:
    def __init__(self, model_id: str | None = None):
        from transformers import AutoImageProcessor, AutoModelForImageClassification

        source = model_id or NSFW_MODEL_ID
        local = {"local_files_only": True} if Path(source).is_dir() else {}
        self.processor = AutoImageProcessor.from_pretrained(source, **local)
        self.model = AutoModelForImageClassification.from_pretrained(source, **local)
        self.model.eval()
        self.device = pick_device()
        self.model.to(self.device)
        self.labels = {index: name.lower() for index, name in self.model.config.id2label.items()}
        self.lock = threading.Lock()
        nsfw_log.info("nsfw model ready on %s", self.device)

    def flagged(self, image: np.ndarray) -> bool:
        with self.lock:
            return self._flagged(image)

    def _flagged(self, image: np.ndarray) -> bool:
        import torch
        from PIL import Image

        rgb = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        inputs = self.processor(images=rgb, return_tensors="pt")
        inputs = {name: tensor.to(self.device) for name, tensor in inputs.items()}
        with torch.no_grad():
            probs = torch.softmax(self.model(**inputs).logits, dim=-1)[0]
        nsfw_score = 0.0
        normal_score = 0.0
        for index, score in enumerate(probs.tolist()):
            name = self.labels.get(index, "")
            if name == "nsfw":
                nsfw_score = score
            elif name == "normal":
                normal_score = score
        return nsfw_score > normal_score
