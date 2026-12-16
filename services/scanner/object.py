import os
import threading
import time

import numpy as np

from common import picture
from services.scanner.utils import FrameModel, ScanHit, ScanNote, ScanSession, ScanState

DIFF_THRESHOLD = float(os.environ.get("FRAME_DIFF_THRESHOLD", "8"))
SCAN_HZ = float(os.environ.get("SCAN_HZ", "30"))
SCAN_INTERVAL = 1 / SCAN_HZ if SCAN_HZ > 0 else 0


class ObjectModel(FrameModel):
    def __init__(self, detect=None):
        if detect is None:
            from services.scanner.segmenters import build_segmenter

            detect = build_segmenter().detect
        self.detect = detect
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
            session.scanned = True
            self.next_at[session.key] = now + SCAN_INTERVAL
        detected = self.detect(image, classes)
        with self.lock:
            state.note_scanned("object", small)
            hit = bool(detected["hit"])
            terminal = None
            if state.on_scan("object", hit) == "win":
                terminal = ScanHit("win", detected["cls"], detected["conf"], detected["mask"])
            return ScanNote("object", hit, terminal)
