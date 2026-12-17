from __future__ import annotations

import logging
import threading
from pathlib import Path

import cv2
import numpy as np

nsfw_log = logging.getLogger("find_it_frenzy.scanner.nsfw")

NSFW_MODEL_ID = "Falconsai/nsfw_image_detection"


def pick_device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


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
        return self.flagged_many([image])[0]

    def flagged_many(self, images: list[np.ndarray]) -> list[bool]:
        """Classifies every image in one forward pass."""
        import torch
        from PIL import Image

        if not images:
            return []
        rgbs = [Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)) for image in images]
        with self.lock:
            inputs = self.processor(images=rgbs, return_tensors="pt")
            inputs = {name: tensor.to(self.device) for name, tensor in inputs.items()}
            with torch.no_grad():
                probs = torch.softmax(self.model(**inputs).logits, dim=-1)
        return [self._verdict(row) for row in probs.tolist()]

    def _verdict(self, probs: list[float]) -> bool:
        nsfw_score = 0.0
        normal_score = 0.0
        for index, score in enumerate(probs):
            name = self.labels.get(index, "")
            if name == "nsfw":
                nsfw_score = score
            elif name == "normal":
                normal_score = score
        return nsfw_score > normal_score
