from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import cv2
import numpy as np

from .geometry import empty_detection, outline_mask

log = logging.getLogger("find_it_frenzy.scanner.object")

MODEL_ID = os.environ.get("SAM3_MODEL", "facebook/sam3").strip() or "facebook/sam3"
CONFIDENCE = float(os.environ.get("SAM3_CONFIDENCE", "0.5").strip() or "0.5")


def _hf_token() -> str:
    token = os.environ.get("HF_TOKEN", "").strip() or os.environ.get("HUGGING_FACE_HUB_TOKEN", "").strip()
    if token:
        return token
    env_file = Path(__file__).resolve().parents[3] / ".env"
    if not env_file.is_file():
        return ""
    for line in env_file.read_text().splitlines():
        raw = line.strip()
        if raw.startswith("export "):
            raw = raw[len("export ") :].strip()
        if "=" not in raw or raw.startswith("#"):
            continue
        key, value = raw.split("=", 1)
        if key.strip() not in {"HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"}:
            continue
        value = value.strip().strip("'\"")
        if value:
            os.environ["HF_TOKEN"] = value
            return value
    return ""


def _engines():
    try:
        from services.scanner import engines
    except ImportError:
        import engines
    return engines


def _score_list(scores) -> list[float]:
    if scores is None:
        return []
    if hasattr(scores, "detach"):
        scores = scores.detach().float().cpu().tolist()
    elif hasattr(scores, "tolist"):
        scores = scores.tolist()
    if isinstance(scores, (int, float)):
        return [float(scores)]
    return [float(score) for score in scores]


def _mask_array(masks, index: int) -> np.ndarray:
    mask = masks[index]
    if hasattr(mask, "detach"):
        mask = mask.detach().cpu().numpy()
    return np.squeeze(np.asarray(mask))


class Sam3Segmenter:
    """Meta SAM 3 concept segmenter via Transformers (`Sam3Model`).

    `model_id` is a Hugging Face repo id or a local snapshot directory
    (config.json plus model.safetensors). facebook/sam3 is gated: set HF_TOKEN
    after accepting the license, or pass a snapshot path.
    """

    def __init__(self, model_id: str | None = None):
        from transformers import Sam3Model, Sam3Processor

        self.source = (model_id or MODEL_ID).strip() or MODEL_ID
        local = Path(self.source).is_dir()
        kwargs = {"local_files_only": True} if local else {}
        token = _hf_token()
        if token and not local:
            kwargs["token"] = token
        try:
            self.processor = Sam3Processor.from_pretrained(self.source, **kwargs)
            self.model = Sam3Model.from_pretrained(self.source, **kwargs)
        except Exception as exc:
            raise RuntimeError(
                f"could not load SAM3 from {self.source}. "
                "facebook/sam3 is gated: accept the license on Hugging Face and set HF_TOKEN, "
                "or pass a local snapshot directory."
            ) from exc
        self.model.eval()
        self.lock = threading.Lock()
        self.device = _engines().pick_device()
        self.model.to(self.device)
        self._warmup()

    def _warmup(self) -> None:
        blank = np.zeros((224, 224, 3), dtype=np.uint8)
        try:
            self._detect(blank, ["object"])
            log.info("sam3 ready on %s (%s)", self.device, self.source)
        except Exception:
            if self.device == "cpu":
                log.exception("sam3 warmup failed")
                raise
            log.exception("sam3 warmup failed on %s, using cpu", self.device)
            self.device = "cpu"
            self.model.to("cpu")
            self._detect(blank, ["object"])
            log.info("sam3 ready on cpu (%s)", self.source)

    def detect(self, image: np.ndarray, classes: list[str]) -> dict:
        names = classes or ["object"]
        with self.lock:
            return self._detect(image, names)

    def _detect(self, image: np.ndarray, classes: list[str]) -> dict:
        best = None
        for name in classes:
            found = self._prompt(image, name)
            if found is None:
                continue
            if best is None or found["conf"] > best["conf"]:
                best = found
        return best or empty_detection(classes)

    def _prompt(self, image: np.ndarray, prompt: str) -> dict | None:
        import torch
        from PIL import Image

        rgb = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        inputs = self.processor(images=rgb, text=prompt, return_tensors="pt").to(self.device)
        sizes = inputs.pop("original_sizes", None)
        model_inputs = {
            key: value
            for key, value in inputs.items()
            if key in {"pixel_values", "input_ids", "attention_mask", "input_boxes", "input_boxes_labels"}
        }
        with torch.no_grad():
            outputs = self.model(**model_inputs)
        if hasattr(sizes, "tolist"):
            sizes = sizes.tolist()
        results = self.processor.post_process_instance_segmentation(
            outputs,
            threshold=CONFIDENCE,
            mask_threshold=0.5,
            target_sizes=sizes,
        )[0]
        scores = _score_list(results.get("scores"))
        masks = results.get("masks")
        print(scores)
        if not scores or masks is None or len(masks) == 0:
            return None
        index = max(range(len(scores)), key=scores.__getitem__)
        return {
            "hit": True,
            "mask": outline_mask(_mask_array(masks, index)),
            "cls": prompt,
            "conf": round(scores[index], 3),
        }
