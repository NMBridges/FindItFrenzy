import os
import threading
import time

import numpy as np

from common import picture
from services.scanner.utils import FrameModel, ScanHit, ScanNote, ScanSession, ScanState

DIFF_THRESHOLD = float(os.environ.get("FRAME_DIFF_THRESHOLD", "8"))
# The rate right after a hit, when a few more hits in a row would win the round.
SCAN_HZ = float(os.environ.get("SCAN_HZ", "30"))
# The rate a stream settles to after misses. Most frames show no target, and each scan costs GPU time.
SCAN_IDLE_HZ = float(os.environ.get("SCAN_IDLE_HZ", "5"))
SCAN_INTERVAL = 1 / SCAN_HZ if SCAN_HZ > 0 else 0
IDLE_INTERVAL = max(SCAN_INTERVAL, 1 / SCAN_IDLE_HZ if SCAN_IDLE_HZ > 0 else 0)
# Each miss stretches the interval by this much, until it reaches IDLE_INTERVAL.
BACKOFF = 1.5


def next_interval(current: float, hit: bool) -> float:
    if hit:
        return SCAN_INTERVAL
    return min(IDLE_INTERVAL, max(current, SCAN_INTERVAL, 0.001) * BACKOFF)


class ObjectModel(FrameModel):
    def __init__(self, detect=None):
        if detect is None:
            from services.scanner.segmenters import build_segmenter

            detect = build_segmenter().detect
        self.detect = detect
        self.states: dict[str, ScanState] = {}
        self.next_at: dict[str, float] = {}
        self.interval: dict[str, float] = {}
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
            self.next_at[session.key] = now + self.interval.get(session.key, SCAN_INTERVAL)
        detected = self.detect(image, classes)
        with self.lock:
            state.note_scanned("object", small)
            hit = bool(detected["hit"])
            interval = next_interval(self.interval.get(session.key, SCAN_INTERVAL), hit)
            self.interval[session.key] = interval
            self.next_at[session.key] = time.monotonic() + interval
            terminal = None
            if state.on_scan("object", hit) == "win":
                terminal = ScanHit("win", detected["cls"], detected["conf"], detected["mask"])
            return ScanNote("object", hit, terminal)
