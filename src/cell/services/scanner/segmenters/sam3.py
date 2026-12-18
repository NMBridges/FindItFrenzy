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
    env_file = Path(__file__).resolve().parents[5] / ".env"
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
    after accepting the license, or pass a snapshot path. `detect_many` runs
    every frame and prompt in one forward pass.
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
        return self.detect_many([image], [classes])[0]

    def detect_many(self, images: list[np.ndarray], classes: list[list[str]]) -> list[dict]:
        """One forward pass for every frame and prompt, so concurrent scans share the GPU."""
        with self.lock:
            return self._detect_many(images, classes)

    def _detect(self, image: np.ndarray, classes: list[str]) -> dict:
        return self._detect_many([image], [classes])[0]

    def _detect_many(self, images: list[np.ndarray], classes: list[list[str]]) -> list[dict]:
        pairs: list[tuple[int, str]] = []
        for index, wanted in enumerate(classes):
            for name in wanted or ["object"]:
                pairs.append((index, name))
        found: list[dict | None] = [None] * len(images)
        if pairs:
            prompted = self._prompt_many([images[index] for index, _name in pairs], [name for _index, name in pairs])
            for (index, _name), detection in zip(pairs, prompted):
                current = found[index]
                if detection is not None and (current is None or detection["conf"] > current["conf"]):
                    found[index] = detection
        return [hit or empty_detection(wanted or ["object"]) for hit, wanted in zip(found, classes)]

    def _prompt_many(self, images: list[np.ndarray], prompts: list[str]) -> list[dict | None]:
        import torch
        from PIL import Image

        if not images:
            return []
        rgbs = [Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)) for image in images]
        inputs = self.processor(images=rgbs, text=prompts, return_tensors="pt").to(self.device)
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
        )
        return [self._best(result, prompt) for result, prompt in zip(results, prompts)]

    def _best(self, result: dict, prompt: str) -> dict | None:
        scores = _score_list(result.get("scores"))
        masks = result.get("masks")
        if not scores or masks is None or len(masks) == 0:
            return None
        index = max(range(len(scores)), key=scores.__getitem__)
        return {
            "hit": True,
            "mask": outline_mask(_mask_array(masks, index)),
            "cls": prompt,
            "conf": round(scores[index], 3),
        }
