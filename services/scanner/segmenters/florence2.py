from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import cv2
import numpy as np

from .geometry import empty_detection, outline

log = logging.getLogger("find_it_frenzy.scanner.object")

# microsoft/Florence-2-base ships custom code that does not load on Transformers 5.
# florence-community/Florence-2-base is that same base checkpoint in the native format.
MODEL_ID = os.environ.get("FLORENCE_MODEL", "florence-community/Florence-2-base").strip() or "florence-community/Florence-2-base"
CONFIDENCE = float(os.environ.get("FLORENCE_CONFIDENCE", "0.25").strip() or "0.25")
TASK = "<OPEN_VOCABULARY_DETECTION>"


def _engines():
    try:
        from services.scanner import engines
    except ImportError:
        import engines
    return engines


def _box_outline(box, width: int, height: int) -> list:
    x1, y1, x2, y2 = (float(value) for value in box)
    points = np.array(
        [[x1 / width, y1 / height], [x2 / width, y1 / height], [x2 / width, y2 / height], [x1 / width, y2 / height]],
        dtype=np.float32,
    )
    return outline(points)


def _polygon_outline(flat, width: int, height: int) -> list:
    coords = np.asarray(flat, dtype=np.float32).reshape(-1, 2)
    if len(coords) < 3:
        return []
    coords[:, 0] /= max(width, 1)
    coords[:, 1] /= max(height, 1)
    return outline(coords)


def _area(points: list) -> float:
    if len(points) < 3:
        return 0.0
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (max(xs) - min(xs)) * (max(ys) - min(ys))


class Florence2Segmenter:
    """Microsoft Florence-2-base via Transformers (`Florence2ForConditionalGeneration`).

    `model_id` defaults to `florence-community/Florence-2-base`, the base checkpoint
    in the native Transformers format, or a local snapshot directory.
    A text class is located with open-vocabulary detection. The outline is the
    returned polygon, or the box when the model does not emit one. Florence-2
    does not score detections, so a hit is reported at confidence 1.0.
    """

    def __init__(self, model_id: str | None = None):
        import torch
        from transformers import AutoProcessor, Florence2ForConditionalGeneration

        self.source = (model_id or MODEL_ID).strip() or MODEL_ID
        local = Path(self.source).is_dir()
        kwargs = {"local_files_only": True} if local else {}
        self.device = _engines().pick_device()
        dtype = torch.float16 if self.device == "cuda" else torch.float32
        try:
            self.processor = AutoProcessor.from_pretrained(self.source, **kwargs)
            self.model = Florence2ForConditionalGeneration.from_pretrained(self.source, dtype=dtype, **kwargs)
        except Exception as exc:
            raise RuntimeError(
                f"could not load Florence-2 from {self.source}. "
                "Use florence-community/Florence-2-base or a local snapshot directory."
            ) from exc
        self.model.eval()
        self.model.to(self.device)
        self.lock = threading.Lock()
        self._warmup()

    def _warmup(self) -> None:
        blank = np.zeros((224, 224, 3), dtype=np.uint8)
        try:
            self._detect(blank, ["object"])
            log.info("florence2 ready on %s (%s)", self.device, self.source)
        except Exception:
            if self.device == "cpu":
                log.exception("florence2 warmup failed")
                raise
            log.exception("florence2 warmup failed on %s, using cpu", self.device)
            self.device = "cpu"
            self.model.to("cpu")
            self.model.float()
            self._detect(blank, ["object"])
            log.info("florence2 ready on cpu (%s)", self.source)

    def detect(self, image: np.ndarray, classes: list[str]) -> dict:
        names = classes or ["object"]
        with self.lock:
            return self._detect(image, names)

    def _detect(self, image: np.ndarray, classes: list[str]) -> dict:
        best = None
        for name in classes:
            found = self._prompt(image, name)
            if found is None or found["conf"] < CONFIDENCE:
                continue
            if best is None or _area(found["mask"]) > _area(best["mask"]):
                best = found
        return best or empty_detection(classes)

    def _prompt(self, image: np.ndarray, prompt: str) -> dict | None:
        import torch
        from PIL import Image

        rgb = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        inputs = self.processor(text=TASK + prompt, images=rgb, return_tensors="pt")
        model_inputs = {
            key: value.to(self.device)
            for key, value in inputs.items()
            if key in {"input_ids", "pixel_values", "attention_mask"}
        }
        if "pixel_values" in model_inputs:
            model_inputs["pixel_values"] = model_inputs["pixel_values"].to(dtype=self.model.dtype)
        with torch.no_grad():
            generated = self.model.generate(
                **model_inputs,
                max_new_tokens=128,
                num_beams=1,
                do_sample=False,
            )
        text = self.processor.batch_decode(generated, skip_special_tokens=False)[0]
        width, height = rgb.size
        parsed = self.processor.post_process_generation(text, task=TASK, image_size=(width, height))
        answer = parsed.get(TASK) or {}
        mask = _best_outline(answer, width, height)
        if not mask:
            return None
        return {"hit": True, "mask": mask, "cls": prompt, "conf": 1.0}


def _best_outline(answer: dict, width: int, height: int) -> list:
    candidates = []
    for flat in answer.get("polygons") or []:
        if flat and isinstance(flat[0], (list, tuple)):
            pieces = flat
        else:
            pieces = [flat]
        for piece in pieces:
            outline_points = _polygon_outline(piece, width, height)
            if outline_points:
                candidates.append(outline_points)
    for box in answer.get("bboxes") or []:
        outline_points = _box_outline(box, width, height)
        if outline_points:
            candidates.append(outline_points)
    if not candidates:
        return []
    return max(candidates, key=_area)
