"""Modal GPU worker for scanner inference.

One container loads the NSFW classifier and the segmenter selected by SEGMENTER
(`yoloe`, `sam3`, or `florence2`) from the finditfrenzy-models Volume. `infer` is the only
method. Modal batches calls to it from every scanner stream in the region, up to
MODAL_MAX_BATCH frames or MODAL_BATCH_WAIT_MS, and each item asks for "detect", "nsfw" or
"ready".

Deploy one app per region, next to the cells that call it, and point each cell's scanners at
its own app with MODAL_APP_NAME:

    MODAL_APP_NAME=finditfrenzy-scanner-naw MODAL_REGION=us-west modal deploy src/cell/services/scanner/modal_app.py
    MODAL_APP_NAME=finditfrenzy-scanner-nae MODAL_REGION=us-east modal deploy src/cell/services/scanner/modal_app.py

    modal volume create finditfrenzy-models
    modal volume put finditfrenzy-models yoloe-26x-seg.pt yoloe-26x-seg.pt
    modal volume put finditfrenzy-models mobileclip2_b.ts mobileclip2_b.ts
    modal volume put finditfrenzy-models nsfw nsfw
    modal deploy src/cell/services/scanner/modal_app.py

SAM 3 downloads facebook/sam3 at startup. That repo is gated: accept the license,
export HF_TOKEN, then deploy. A local snapshot uploaded to sam3/ (config.json and
model.safetensors) is used instead when it is present. SEGMENTER chooses the
model. YOLOE_MODEL, YOLOE_CONFIDENCE, SAM3_MODEL, SAM3_CONFIDENCE, FLORENCE_MODEL,
FLORENCE_CONFIDENCE, MODAL_GPU, MODAL_SCALEDOWN_WINDOW, MODAL_APP_NAME, MODAL_REGION,
MODAL_MAX_CONTAINERS, MODAL_MAX_BATCH, and MODAL_BATCH_WAIT_MS are read on the machine
that deploys this file.

The scanner calls them when INFERENCE_MODE=modal, and that process requires
MODAL_TOKEN_ID and MODAL_TOKEN_SECRET.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import modal

APP_NAME = os.environ.get("MODAL_APP_NAME", "").strip() or "finditfrenzy-scanner"
# Empty lets Modal place containers anywhere. A cell's region keeps frames off long links.
REGION = os.environ.get("MODAL_REGION", "").strip() or None
MAX_CONTAINERS = int(os.environ.get("MODAL_MAX_CONTAINERS", "2"))
MAX_BATCH = int(os.environ.get("MODAL_MAX_BATCH", "16"))
# How long a frame waits for others to share its batch. Part of every scan's latency.
BATCH_WAIT_MS = int(os.environ.get("MODAL_BATCH_WAIT_MS", "15"))
VOLUME_NAME = "finditfrenzy-models"
REMOTE_ROOT = Path("/root/finditfrenzy")
MODEL_MOUNT = "/models"
WEIGHTS_NAME = "yoloe-26x-seg.pt"
TEXT_NAME = "mobileclip2_b.ts"
NSFW_DIR = "nsfw"

if (REMOTE_ROOT / "services" / "scanner" / "engines.py").is_file():
    ROOT = REMOTE_ROOT
else:
    ROOT = Path(__file__).resolve().parents[2]

SCANNER_DIR = ROOT / "services" / "scanner"
if SCANNER_DIR.is_dir() and str(SCANNER_DIR) not in sys.path:
    sys.path.insert(0, str(SCANNER_DIR))

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("git", "ca-certificates", "libgl1", "libglib2.0-0", "libxcb1")
    .pip_install(
        "torch",
        "torchvision",
        extra_index_url="https://download.pytorch.org/whl/cu124",
    )
    .pip_install(
        "numpy>=1.23.0",
        "matplotlib>=3.3.0",
        "opencv-python-headless>=4.10,!=4.13.0.90",
        "pillow>=10",
        "pyyaml>=5.3.1",
        "requests>=2.23.0",
        "psutil>=5.8.0",
        "polars>=0.20.4",
        "ultralytics-thop>=2.2.4",
        "ultralytics-platform>=0.2.0",
        "transformers>=5.0",
        "clip @ git+https://github.com/ultralytics/CLIP.git@7ffa84b3bfa40c42ecc1c77147a855e69cb2dd40",
    )
    .run_commands("pip install --no-deps 'ultralytics>=8.4'")
    .add_local_dir(
        str(SCANNER_DIR),
        remote_path=str(REMOTE_ROOT / "services" / "scanner"),
        ignore=["**/__pycache__/**", "**/.venv/**"],
    )
)

app = modal.App(APP_NAME, image=image)
models = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)


def _setting(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def _runtime_env() -> dict[str, str]:
    # Captured on the machine that deploys this file, then baked into the container.
    return {
        "SEGMENTER": _setting("SEGMENTER", "yoloe").lower(),
        "YOLOE_MODEL": _setting("YOLOE_MODEL", WEIGHTS_NAME),
        "YOLOE_CONFIDENCE": _setting("YOLOE_CONFIDENCE", "0.25"),
        "SAM3_MODEL": _setting("SAM3_MODEL", "facebook/sam3"),
        "SAM3_CONFIDENCE": _setting("SAM3_CONFIDENCE", "0.5"),
        "FLORENCE_MODEL": _setting("FLORENCE_MODEL", "florence-community/Florence-2-base"),
        "FLORENCE_CONFIDENCE": _setting("FLORENCE_CONFIDENCE", "0.25"),
    }


def _secrets() -> list:
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        return []
    return [modal.Secret.from_dict({"HF_TOKEN": token})]


def _segmenter_name() -> str:
    return os.environ.get("SEGMENTER", "yoloe").strip().lower() or "yoloe"


def _weights_ready() -> bool:
    root = Path(MODEL_MOUNT)
    if not (root / NSFW_DIR / "config.json").is_file():
        return False
    if _segmenter_name() == "yoloe":
        return _yoloe_weights().is_file() and (root / TEXT_NAME).is_file()
    return True


def _yoloe_weights() -> Path:
    chosen = _setting("YOLOE_MODEL", WEIGHTS_NAME)
    path = Path(chosen)
    if path.is_absolute():
        return path
    return Path(MODEL_MOUNT) / chosen


def _segmenter_options(name: str) -> dict:
    if name == "yoloe":
        return {"weights": str(_yoloe_weights())}
    if name == "sam3":
        snapshot = Path(MODEL_MOUNT) / "sam3"
        chosen = _setting("SAM3_MODEL", "facebook/sam3")
        if chosen == "facebook/sam3" and (snapshot / "config.json").is_file():
            return {"model_id": str(snapshot)}
        return {"model_id": chosen}
    if name == "florence2":
        snapshot = Path(MODEL_MOUNT) / "florence2"
        chosen = _setting("FLORENCE_MODEL", "florence-community/Florence-2-base")
        if chosen == "florence-community/Florence-2-base" and (snapshot / "config.json").is_file():
            return {"model_id": str(snapshot)}
        return {"model_id": chosen}
    snapshot = Path(MODEL_MOUNT) / name
    if (snapshot / "config.json").is_file():
        return {"model_id": str(snapshot)}
    return {}


@app.cls(
    gpu=os.environ.get("MODAL_GPU", "T4"),
    volumes={MODEL_MOUNT: models},
    timeout=600,
    scaledown_window=int(os.environ.get("MODAL_SCALEDOWN_WINDOW", "120")),
    max_containers=MAX_CONTAINERS,
    region=REGION,
    env=_runtime_env(),
    secrets=_secrets(),
)
class Scanner:
    @modal.enter()
    def setup(self) -> None:
        if not _weights_ready():
            models.reload()
        if not _weights_ready():
            name = _segmenter_name()
            if name == "yoloe":
                missing = "Upload yoloe-26x-seg.pt, mobileclip2_b.ts, and nsfw/"
            else:
                missing = f"Upload nsfw/. SEGMENTER={name} downloads its own weights (set HF_TOKEN for gated repos)"
            raise FileNotFoundError(
                f"models missing on Volume {VOLUME_NAME}. {missing} with: modal volume put {VOLUME_NAME} <file> <remote>"
            )
        os.chdir(MODEL_MOUNT)
        if str(REMOTE_ROOT / "services" / "scanner") not in sys.path:
            sys.path.insert(0, str(REMOTE_ROOT / "services" / "scanner"))
        from engines import NSFWEngine
        from segmenters import build_segmenter

        name = _segmenter_name()
        self.lock = threading.Lock()
        self.objects = build_segmenter(name, **_segmenter_options(name))
        self.nsfw_model = NSFWEngine(str(Path(MODEL_MOUNT) / NSFW_DIR))

    def _detect(self, images: list, classes: list[list[str]]) -> list[dict]:
        many = getattr(self.objects, "detect_many", None)
        if many is not None:
            return many(images, classes)
        return [self.objects.detect(image, wanted) for image, wanted in zip(images, classes)]

    @modal.batched(max_batch_size=MAX_BATCH, wait_ms=BATCH_WAIT_MS)
    def infer(self, tasks: list[str], jpegs: list[bytes], classes: list[list[str]]) -> list[dict]:
        from jpeg import decode_bgr_jpeg

        results: list[dict] = [{} for _ in tasks]
        detect = [index for index, task in enumerate(tasks) if task == "detect"]
        nsfw = [index for index, task in enumerate(tasks) if task == "nsfw"]
        for index, task in enumerate(tasks):
            if task == "ready":
                results[index] = {"ready": self.objects is not None and self.nsfw_model is not None}
            elif task not in ("detect", "nsfw"):
                results[index] = {"error": f"unknown task {task}"}
        with self.lock:
            if detect:
                images = [decode_bgr_jpeg(jpegs[index]) for index in detect]
                found = self._detect(images, [classes[index] for index in detect])
                for index, result in zip(detect, found):
                    results[index] = result
            if nsfw:
                images = [decode_bgr_jpeg(jpegs[index]) for index in nsfw]
                flagged = self.nsfw_model.flagged_many(images)
                for index, verdict in zip(nsfw, flagged):
                    results[index] = {"flagged": bool(verdict)}
        return results
