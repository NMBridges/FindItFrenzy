import os
from abc import ABC, abstractmethod
from collections import deque

import numpy as np


class ScanSession:
    def __init__(self, lobby_id: str, round_id: str, user_id: str, target: str):
        self.lobby_id = lobby_id
        self.round_id = round_id
        self.user_id = user_id
        self.target = target
        self.key = f"{lobby_id}.{round_id}.{user_id}"
        self.scanned = False


class ScanHit:
    def __init__(self, kind: str, cls: str = "", conf: float = 0, mask: list | None = None):
        self.kind = kind
        self.cls = cls
        self.conf = conf
        self.mask = mask or []


class ScanNote:
    def __init__(self, channel: str, hit: bool, terminal: ScanHit | None = None):
        self.channel = channel
        self.hit = hit
        self.terminal = terminal


class FrameModel(ABC):
    @abstractmethod
    def scan_frame(self, session: ScanSession, image: np.ndarray) -> ScanNote | None:
        """Inspect one decoded frame. Return a scan note, or nothing when the frame was skipped."""


CHANNELS = {
    "object": {
        "window": int(os.environ.get("OBJECT_WINDOW", "5")),
        "hits": int(os.environ.get("OBJECT_HITS", "3")),
        "kind": "win",
        "flag": "won",
    },
    "nsfw": {
        "window": int(os.environ.get("NSFW_WINDOW", "5")),
        "hits": int(os.environ.get("NSFW_HITS", "3")),
        "kind": "kick",
        "flag": "kicked",
    },
}


class ScanState:
    def __init__(self):
        self.scans = {}
        self.last_hit = {}
        self.last_small = {}
        for channel, spec in CHANNELS.items():
            self.scans[channel] = deque(maxlen=spec["window"])
            self.last_hit[channel] = False
            self.last_small[channel] = None
        self.won = False
        self.kicked = False

    def should_scan(self, channel: str, small: np.ndarray, threshold: float = 1.5) -> bool:
        if self.won or self.kicked:
            return False
        previous = self.last_small[channel]
        if previous is None or self.last_hit[channel]:
            return True
        delta = np.abs(small.astype(np.float32) - previous.astype(np.float32))
        return float(delta.mean()) >= threshold

    def note_scanned(self, channel: str, small: np.ndarray) -> None:
        self.last_small[channel] = small

    def on_scan(self, channel: str, hit: bool) -> str | None:
        spec = CHANNELS[channel]
        scans = self.scans[channel]
        self.last_hit[channel] = hit
        scans.append(bool(hit))
        if getattr(self, spec["flag"]) or not hit:
            return None
        if sum(scans) < spec["hits"]:
            return None
        setattr(self, spec["flag"], True)
        return spec["kind"]
