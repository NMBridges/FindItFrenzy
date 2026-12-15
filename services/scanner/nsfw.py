import os
import random
import threading

import numpy as np

from common import picture
from services.scanner.utils import FrameModel, ScanHit, ScanNote, ScanSession, ScanState

NSFW_SAMPLE_RATE = 0.25
DIFF_THRESHOLD = float(os.environ.get("FRAME_DIFF_THRESHOLD", "8"))


class NSFWModel(FrameModel):
    def __init__(self, classify=None):
        if classify is None:
            from services.scanner.engines import NSFWEngine

            classify = NSFWEngine().flagged
        self.classify = classify
        self.states: dict[str, ScanState] = {}
        self.lock = threading.Lock()

    def scan_frame(self, session: ScanSession, image: np.ndarray) -> ScanNote | None:
        with self.lock:
            state = self.states.setdefault(session.key, ScanState())
            if state.kicked:
                return None
            small = picture.downscale(image)
            if not state.should_scan("nsfw", small, DIFF_THRESHOLD) or random.random() >= NSFW_SAMPLE_RATE:
                return None
            session.scanned = True
        hit = self.classify(image)
        with self.lock:
            state.note_scanned("nsfw", small)
            terminal = ScanHit("kick") if state.on_scan("nsfw", hit) == "kick" else None
        return ScanNote("nsfw", hit, terminal)
