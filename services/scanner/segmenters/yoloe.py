from __future__ import annotations

import logging
import os
import threading
from typing import TYPE_CHECKING

import numpy as np

from .geometry import empty_detection, outline

if TYPE_CHECKING:
    import torch

log = logging.getLogger("find_it_frenzy.scanner.object")

WEIGHTS = os.environ.get("YOLOE_MODEL", "yoloe-26x-seg.pt").strip() or "yoloe-26x-seg.pt"
CONFIDENCE = float(os.environ.get("YOLOE_CONFIDENCE", "0.25").strip() or "0.25")


def _engines():
    try:
        from services.scanner import engines
    except ImportError:
        import engines
    return engines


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
    empty = empty_detection(classes)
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


class YoloeSegmenter:
    """Ultralytics YOLOE open-vocabulary segmenter. `weights` is a .pt path."""

    def __init__(self, weights: str | None = None):
        from ultralytics import YOLOE

        self.weights = weights or WEIGHTS
        self.model = YOLOE(self.weights)
        self.cache: dict[str, torch.Tensor] = {}
        self.active = ["object"]
        self.lock = threading.Lock()
        self.model.set_classes(["object"], cached_embeddings(self.model, self.cache, ["object"]))
        self.device = _engines().pick_device()
        blank = np.zeros((64, 64, 3), dtype=np.uint8)
        try:
            predict(self.model, blank, self.device)
            log.info("%s ready on %s", self.weights, self.device)
        except Exception:
            log.exception("%s warmup failed on %s, using cpu", self.weights, self.device)
            self.device = "cpu"
            predict(self.model, blank, "cpu")

    def detect(self, image: np.ndarray, classes: list[str]) -> dict:
        names = classes or ["object"]
        with self.lock:
            use_classes(self.model, self.cache, names, self.active)
            return detection_for(predict(self.model, image, self.device), names)
