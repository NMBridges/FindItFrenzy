"""Measures how many rounds one scanner worker can read at once, to set SCAN_PREFETCH.

Runs synthetic player streams through the same models the worker uses (INFERENCE_MODE local
or modal) at increasing numbers of rounds, and prints the scan rate and latency at each.
Pick the largest round count whose p95 latency stays under the budget and whose streams
still reach SCAN_IDLE_HZ, then set SCAN_PREFETCH to it on that machine size.

    PYTHONPATH=src/cell:src python scripts/profile_scanner.py --rounds 1,2,4,8,12,16 --players 3
"""

import argparse
import asyncio
import os
import random
import resource
import statistics
import time

import cv2
import numpy as np

from services.scanner.object import SCAN_IDLE_HZ
from services.scanner.utils import ScanSession
from services.scanner.worker import load_models

WIDTH, HEIGHT = 640, 360


def _frame(seed: int) -> np.ndarray:
    # Changes every frame, so the frame-difference check never skips it.
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (HEIGHT, WIDTH, 3), dtype=np.uint8)


async def _stream(models, session: ScanSession, fps: float, until: float, latencies: list, scans: list) -> None:
    seed = random.randrange(1 << 30)
    period = 1 / fps
    while time.monotonic() < until:
        started = time.monotonic()
        image = cv2.cvtColor(_frame(seed), cv2.COLOR_RGB2BGR)
        seed += 1
        for model in models:
            before = time.monotonic()
            note = await asyncio.to_thread(model.scan_frame, session, image)
            if note is not None:
                latencies.append(time.monotonic() - before)
                if note.channel == "object":
                    scans.append(session.key)
        await asyncio.sleep(max(0.0, period - (time.monotonic() - started)))


async def _run(models, rounds: int, players: int, fps: float, seconds: float) -> dict:
    latencies: list[float] = []
    scans: list[str] = []
    until = time.monotonic() + seconds
    cpu_before = resource.getrusage(resource.RUSAGE_SELF)
    wall_before = time.monotonic()
    streams = [
        _stream(models, ScanSession(f"lobby{r}", f"round{r}", f"player{p}", "spoon"), fps, until, latencies, scans)
        for r in range(rounds)
        for p in range(players)
    ]
    await asyncio.gather(*streams)
    cpu_after = resource.getrusage(resource.RUSAGE_SELF)
    wall = time.monotonic() - wall_before
    cpu = (cpu_after.ru_utime - cpu_before.ru_utime) + (cpu_after.ru_stime - cpu_before.ru_stime)
    ordered = sorted(latencies) or [0.0]
    return {
        "rounds": rounds,
        "streams": rounds * players,
        "object_hz_per_stream": len(scans) / max(wall, 1e-9) / (rounds * players),
        "p50_ms": statistics.median(ordered) * 1000,
        "p95_ms": ordered[int(0.95 * (len(ordered) - 1))] * 1000,
        "cpu_cores": cpu / max(wall, 1e-9),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rounds", default="1,2,4,8", help="comma-separated round counts to try")
    parser.add_argument("--players", type=int, default=3)
    parser.add_argument("--fps", type=float, default=15, help="frames each player's track delivers")
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--budget-ms", type=float, default=400, help="p95 scan latency to stay under")
    args = parser.parse_args()

    models, prepare = load_models()
    if prepare is not None:
        prepare()
    print(f"inference {os.environ.get('INFERENCE_MODE', 'local')}, {args.players} players, {args.fps} fps")
    print("rounds  streams  object Hz/stream  p50 ms  p95 ms  cpu cores")
    best = 0
    for rounds in [int(value) for value in args.rounds.split(",") if value.strip()]:
        row = await _run(models, rounds, args.players, args.fps, args.seconds)
        print(
            f"{row['rounds']:>6}  {row['streams']:>7}  {row['object_hz_per_stream']:>16.1f}"
            f"  {row['p50_ms']:>6.0f}  {row['p95_ms']:>6.0f}  {row['cpu_cores']:>9.2f}"
        )
        if row["p95_ms"] <= args.budget_ms and row["object_hz_per_stream"] >= SCAN_IDLE_HZ * 0.9:
            best = rounds
    print(f"suggested SCAN_PREFETCH={best or 1}")


if __name__ == "__main__":
    asyncio.run(main())
