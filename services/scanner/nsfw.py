import logging
import random
import threading

import cv2
import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForImageClassification

from hh.scan import ScanState
from services.scanner.model import FrameModel, ScanHit, ScanSession

log = logging.getLogger("find_it_frenzy.scanner.nsfw")

MODEL_ID = "Falconsai/nsfw_image_detection"
NSFW_SAMPLE_RATE = 0.25


class NSFWModel(FrameModel):
    def __init__(self):
        self.processor = AutoImageProcessor.from_pretrained(MODEL_ID)
        self.model = AutoModelForImageClassification.from_pretrained(MODEL_ID)
        self.model.eval()
        self.device = "cpu"
        if torch.cuda.is_available():
            self.device = "cuda"
        elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            self.device = "mps"
        self.model.to(self.device)
        self.labels = {index: name.lower() for index, name in self.model.config.id2label.items()}
        self.states: dict[str, ScanState] = {}
        self.lock = threading.Lock()
        log.info("nsfw model ready on %s", self.device)

    def flagged(self, image: np.ndarray) -> bool:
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

    def scan_frame(self, session: ScanSession, image: np.ndarray) -> ScanHit | None:
        with self.lock:
            state = self.states.setdefault(session.key, ScanState())
            if state.kicked or random.random() >= NSFW_SAMPLE_RATE:
                return None
            session.scanned = True
            kick = state.on_scan("nsfw", self.flagged(image)) == "kick"
        if kick:
            return ScanHit("kick")
        return None
