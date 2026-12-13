from collections import deque

import numpy as np

INITIAL_NSFW_SAMPLE_RATE = 0.1
SCAN_WINDOW_SIZE = 1
SCAN_HITS_NEEDED_IN_WINDOW = 1


class ScanState:
    def __init__(self):
        self.scans = deque(maxlen=SCAN_WINDOW_SIZE)
        self.confirming = False
        self.nsfw_rate = INITIAL_NSFW_SAMPLE_RATE
        self.won = False
        self.kicked = False
        self.last_small = None

    def should_scan(self, small: np.ndarray, threshold: float = 8.0) -> bool:
        if self.won or self.kicked:
            return False
        if self.last_small is None or self.confirming:
            return True
        delta = np.abs(small.astype(np.float32) - self.last_small.astype(np.float32))
        return float(delta.mean()) >= threshold

    def note_scanned(self, small: np.ndarray) -> None:
        self.last_small = small

    def on_detection(self, hit: bool) -> str | None:
        self.scans.append(bool(hit))
        if hit:
            self.confirming = True
        elif self.confirming and not any(self.scans):
            self.confirming = False
        if hit and sum(self.scans) >= SCAN_HITS_NEEDED_IN_WINDOW and not self.won:
            self.won = True
            self.confirming = False
            return "win"
        return None

    def on_nsfw(self, flagged: bool) -> str | None:
        if self.kicked:
            return None
        if flagged:
            self.nsfw_rate += 0.5
        else:
            self.nsfw_rate = max(INITIAL_NSFW_SAMPLE_RATE, self.nsfw_rate - 0.05)
        if self.nsfw_rate >= 1:
            self.kicked = True
            self.confirming = False
            return "kick"
        return None
