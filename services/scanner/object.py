import logging
import os
import threading
import time

import cv2
import numpy as np
import torch
from ultralytics import YOLOE

from common import picture
from services.scanner.utils import FrameModel, ScanHit, ScanNote, ScanSession, ScanState

log = logging.getLogger("find_it_frenzy.scanner.object")

DETECTOR = os.environ.get("DETECTOR", "yoloe-26x-seg.pt")
CONFIDENCE = float(os.environ.get("CONFIDENCE", "0.25"))
DIFF_THRESHOLD = float(os.environ.get("FRAME_DIFF_THRESHOLD", "8"))
SCAN_HZ = float(os.environ.get("SCAN_HZ", "30"))
SCAN_INTERVAL = 1 / SCAN_HZ if SCAN_HZ > 0 else 0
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


def detection_for(result, classes: list[str], width: int, height: int) -> dict:
    allowed = set(classes)
    best = None
    if result is None or result.boxes is None:
        return {"hit": False, "mask": [], "cls": classes[0] if classes else "", "conf": 0}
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
    return best or {"hit": False, "mask": [], "cls": classes[0] if classes else "", "conf": 0}


def predict(model, image: np.ndarray, device: str):
    options = {"verbose": False, "device": device, "conf": CONFIDENCE}
    if device == "cuda":
        options["quantize"] = 16
    return model.predict([image], **options)[0]


class ObjectModel(FrameModel):
    def __init__(self):
        self.model = YOLOE(DETECTOR)
        self.cache: dict[str, torch.Tensor] = {}
        self.active = ["object"]
        self.model.set_classes(["object"], cached_embeddings(self.model, self.cache, ["object"]))
        self.device = "cpu"
        if torch.cuda.is_available():
            self.device = "cuda"
        elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            self.device = "mps"
        # self.device = "cpu" # override for testing
        blank = np.zeros((64, 64, 3), dtype=np.uint8)
        try:
            predict(self.model, blank, self.device)
            log.info("%s ready on %s", DETECTOR, self.device)
        except Exception:
            log.exception("%s warmup failed on %s, using cpu", DETECTOR, self.device)
            self.device = "cpu"
            predict(self.model, blank, "cpu")
        self.states: dict[str, ScanState] = {}
        self.next_at: dict[str, float] = {}
        self.lock = threading.Lock()

    def scan_frame(self, session: ScanSession, image: np.ndarray) -> ScanNote | None:
        with self.lock:
            state = self.states.setdefault(session.key, ScanState())
            now = time.monotonic()
            if now < self.next_at.get(session.key, 0):
                return None
            small = picture.downscale(image)
            if not state.should_scan("object", small, DIFF_THRESHOLD):
                return None
            classes = [session.target] if session.target else ["object"]
            use_classes(self.model, self.cache, classes, self.active)
            height, width = image.shape[:2]
            session.scanned = True
            detected = detection_for(predict(self.model, image, self.device), classes, width, height)
            state.note_scanned("object", small)
            self.next_at[session.key] = now + SCAN_INTERVAL
            hit = bool(detected["hit"])
            terminal = None
            if state.on_scan("object", hit) == "win":
                terminal = ScanHit("win", detected["cls"], detected["conf"], detected["mask"])
            return ScanNote("object", hit, terminal)
