"""Open-vocabulary segmenters.

SEGMENTER picks which implementation runs (default `yoloe`). Each model has its
own weights and cutoff: YOLOE_MODEL, YOLOE_CONFIDENCE, SAM3_MODEL,
SAM3_CONFIDENCE, FLORENCE_MODEL, FLORENCE_CONFIDENCE.

Every segmenter exposes `detect(image, classes) -> {"hit", "mask", "cls", "conf"}`.

To add a model, add a module next to `yoloe.py`, one entry in SEGMENTERS, and
that module's own model and confidence env vars.
"""

from __future__ import annotations

import importlib
import os

SEGMENTERS = {
    "yoloe": ("segmenters.yoloe", "YoloeSegmenter"),
    "sam3": ("segmenters.sam3", "Sam3Segmenter"),
    "florence2": ("segmenters.florence2", "Florence2Segmenter"),
}


def segmenter_name() -> str:
    return os.environ.get("SEGMENTER", "yoloe").strip().lower() or "yoloe"


def _load(module_name: str, class_name: str):
    last = None
    for candidate in (f"services.scanner.{module_name}", module_name):
        try:
            module = importlib.import_module(candidate)
        except ModuleNotFoundError as exc:
            missing = exc.name or ""
            if missing == candidate or candidate.startswith(missing + "."):
                last = exc
                continue
            raise
        return getattr(module, class_name)
    raise last or ModuleNotFoundError(module_name)


def build_segmenter(name: str | None = None, **options):
    key = (name or segmenter_name()).strip().lower()
    spec = SEGMENTERS.get(key)
    if spec is None:
        known = ", ".join(sorted(SEGMENTERS))
        raise SystemExit(f"SEGMENTER must be one of {known}, got {key!r}")
    segmenter = _load(*spec)(**options)
    return segmenter
