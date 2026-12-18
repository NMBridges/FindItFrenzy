"""Coalesces concurrent local inference calls the way Modal's @batched does.

MODAL_MAX_BATCH and MODAL_BATCH_WAIT_MS are the same knobs the deployed scanner
reads. A call waits up to that window for other frames, then one forward pass
covers the group. The modal app imports the same limits.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable

MAX_BATCH = int(os.environ.get("MODAL_MAX_BATCH", "16"))
BATCH_WAIT_MS = int(os.environ.get("MODAL_BATCH_WAIT_MS", "15"))


class _Slot:
    def __init__(self, args: tuple):
        self.args = args
        self.event = threading.Event()
        self.result = None
        self.error: BaseException | None = None


class Batcher:
    """One in-flight group. Callers block until their own item comes back."""

    def __init__(self, run: Callable[[list[tuple]], list], max_batch: int = MAX_BATCH, wait_ms: int = BATCH_WAIT_MS):
        self.run = run
        self.max_batch = max(1, max_batch)
        self.wait = max(0, wait_ms) / 1000
        self.cv = threading.Condition()
        self.pending: list[_Slot] = []
        self.running = False

    def __call__(self, *args):
        slot = _Slot(args)
        with self.cv:
            self.pending.append(slot)
            self.cv.notify()
            start = not self.running
            if start:
                self.running = True
        if start:
            self._drain_one()
        else:
            slot.event.wait()
        if slot.error is not None:
            raise slot.error
        return slot.result

    def _take(self) -> list[_Slot]:
        deadline = time.monotonic() + self.wait
        with self.cv:
            while len(self.pending) < self.max_batch:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cv.wait(remaining)
            count = min(len(self.pending), self.max_batch)
            batch = self.pending[:count]
            del self.pending[:count]
            return batch

    def _drain_one(self) -> None:
        batch: list[_Slot] = []
        try:
            batch = self._take()
            if not batch:
                return
            results = self.run([item.args for item in batch])
            if len(results) != len(batch):
                raise RuntimeError(f"batch of {len(batch)} returned {len(results)} results")
            for item, result in zip(batch, results):
                item.result = result
        except Exception as exc:
            for item in batch:
                item.error = exc
                item.result = None
        finally:
            for item in batch:
                item.event.set()
            with self.cv:
                if self.pending:
                    # This caller has its answer. A later group needs its own thread.
                    threading.Thread(target=self._drain_one, daemon=True).start()
                else:
                    self.running = False


def batch_detect(segmenter, max_batch: int = MAX_BATCH, wait_ms: int = BATCH_WAIT_MS):
    """Groups detect(image, classes) calls. Uses detect_many when the model has one."""

    def run(calls: list[tuple]) -> list:
        images = [call[0] for call in calls]
        classes = [call[1] for call in calls]
        many = getattr(segmenter, "detect_many", None)
        if many is not None:
            return many(images, classes)
        return [segmenter.detect(image, wanted) for image, wanted in zip(images, classes)]

    return Batcher(run, max_batch, wait_ms)


def batch_classify(engine, max_batch: int = MAX_BATCH, wait_ms: int = BATCH_WAIT_MS):
    """Groups classify(image) calls into one flagged_many pass."""

    def run(calls: list[tuple]) -> list:
        return engine.flagged_many([call[0] for call in calls])

    return Batcher(run, max_batch, wait_ms)
