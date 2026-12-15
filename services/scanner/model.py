from abc import ABC, abstractmethod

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
