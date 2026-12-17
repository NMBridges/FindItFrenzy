import os

import modal
import numpy as np

from services.scanner.jpeg import encode_bgr_jpeg

APP_NAME = "finditfrenzy-scanner"
CLASS_NAME = "Scanner"


def _require_modal_env() -> None:
    missing = [key for key in ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET") if not os.environ.get(key, "").strip()]
    if missing:
        raise SystemExit(f"INFERENCE_MODE=modal requires {', '.join(missing)}")
    # An empty value still overrides the token's default environment.
    if not os.environ.get("MODAL_ENVIRONMENT", "").strip():
        os.environ.pop("MODAL_ENVIRONMENT", None)


class ModalScanner:
    def __init__(self):
        _require_modal_env()
        self.app_name = os.environ.get("MODAL_APP_NAME", APP_NAME).strip() or APP_NAME
        self.class_name = os.environ.get("MODAL_CLS_NAME", CLASS_NAME).strip() or CLASS_NAME
        environment = os.environ.get("MODAL_ENVIRONMENT", "").strip()
        lookup = {"environment_name": environment} if environment else {}
        self._remote = modal.Cls.from_name(self.app_name, self.class_name, **lookup)()

    def _infer(self, task: str, jpeg: bytes, classes: list[str]) -> dict:
        # Modal batches these with other scanners' calls on the same GPU container.
        raw = self._remote.infer.remote(task, jpeg, classes)
        if not isinstance(raw, dict) or "error" in raw:
            raise RuntimeError(f"modal {task} returned an invalid result")
        return raw

    def warm(self) -> None:
        if self._infer("ready", b"", []).get("ready") is not True:
            raise RuntimeError("modal scanner did not become ready")

    def detect(self, image: np.ndarray, classes: list[str]) -> dict:
        raw = self._infer("detect", encode_bgr_jpeg(image), list(classes))
        if "hit" not in raw:
            raise RuntimeError("modal detect returned an invalid result")
        return {
            "hit": bool(raw["hit"]),
            "mask": raw.get("mask") or [],
            "cls": str(raw.get("cls") or ""),
            "conf": float(raw.get("conf") or 0),
        }

    def classify(self, image: np.ndarray) -> bool:
        return bool(self._infer("nsfw", encode_bgr_jpeg(image), []).get("flagged"))
