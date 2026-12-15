"""Modal GPU worker for scanner inference.

One container loads both models from the finditfrenzy-models Volume. `detect` and
`nsfw` are the two methods.

    modal volume create finditfrenzy-models
    modal volume put finditfrenzy-models yoloe-26x-seg.pt yoloe-26x-seg.pt
    modal volume put finditfrenzy-models mobileclip2_b.ts mobileclip2_b.ts
    modal volume put finditfrenzy-models nsfw nsfw
    modal deploy services/scanner/modal_app.py

The scanner calls them when INFERENCE_MODE=modal. Tokens come from ~/.modal.toml,
or from MODAL_TOKEN_ID and MODAL_TOKEN_SECRET. MODAL_GPU and MODAL_SCALEDOWN_WINDOW
are read on the machine that deploys this file.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import modal

APP_NAME = "finditfrenzy-scanner"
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
        "transformers>=4.46",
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


def _weights_ready() -> bool:
    root = Path(MODEL_MOUNT)
    return (
        (root / WEIGHTS_NAME).is_file()
        and (root / TEXT_NAME).is_file()
        and (root / NSFW_DIR / "config.json").is_file()
    )


@app.cls(
    gpu=os.environ.get("MODAL_GPU", "T4"),
    volumes={MODEL_MOUNT: models},
    timeout=120,
    scaledown_window=int(os.environ.get("MODAL_SCALEDOWN_WINDOW", "120")),
    max_containers=1,
)
class Scanner:
    @modal.enter()
    def setup(self) -> None:
        if not _weights_ready():
            models.reload()
        if not _weights_ready():
            raise FileNotFoundError(
                f"models missing on Volume {VOLUME_NAME}. Upload yoloe-26x-seg.pt, "
                f"mobileclip2_b.ts, and nsfw/ with: modal volume put {VOLUME_NAME} <file> <remote>"
            )
        os.chdir(MODEL_MOUNT)
        if str(REMOTE_ROOT / "services" / "scanner") not in sys.path:
            sys.path.insert(0, str(REMOTE_ROOT / "services" / "scanner"))
        from engines import NSFWEngine, ObjectEngine

        self.lock = threading.Lock()
        self.objects = ObjectEngine(str(Path(MODEL_MOUNT) / WEIGHTS_NAME))
        self.nsfw_model = NSFWEngine(str(Path(MODEL_MOUNT) / NSFW_DIR))

    @modal.method()
    def ready(self) -> bool:
        return self.objects is not None and self.nsfw_model is not None

    @modal.method()
    def detect(self, jpeg: bytes, classes: list[str]) -> dict:
        from jpeg import decode_bgr_jpeg

        image = decode_bgr_jpeg(jpeg)
        with self.lock:
            return self.objects.detect(image, classes)

    @modal.method()
    def nsfw(self, jpeg: bytes) -> bool:
        from jpeg import decode_bgr_jpeg

        image = decode_bgr_jpeg(jpeg)
        with self.lock:
            return self.nsfw_model.flagged(image)
