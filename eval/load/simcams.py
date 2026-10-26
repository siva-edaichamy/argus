"""One load-test process: K simulated cameras running the real ag-vision worker code.

Each camera is a real CameraWorker (decode, Triton call, tracking, zones, wall JPEG) on a looped file.
The bus is a null publisher, so load-test events never reach RabbitMQ or Greenplum. Prints one JSON
line with what this process measured over the window. Started by run_load.py, not by hand.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "vision"))

import av  # noqa: E402

from ag_vision import worker as W  # noqa: E402
from ag_vision.bus import Publisher  # noqa: E402
from ag_vision import config  # noqa: E402
from ag_vision.config import Camera  # noqa: E402
from ag_vision.prefilter import MotionPrefilter, PrefilterSettings  # noqa: E402
from ag_vision.zones import FULL_FRAME  # noqa: E402
from ag_vision.detect import Detector  # noqa: E402


class TimedDetector(Detector):
    """The real detector, plus a record of every call's round trip in ms."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.ms: list[float] = []

    def __call__(self, rgb):
        t0 = time.perf_counter()
        try:
            return super().__call__(rgb)
        finally:
            self.ms.append((time.perf_counter() - t0) * 1000)


def scaled_frames(width: int):
    """sources.frames for files, but FFmpeg scales while converting to RGB (one pass, no full-size copy)."""

    def frames(url: str, fps: float, _max_width: int | None = None, _clip=None):  # load test: no clip buffer
        while True:
            with av.open(url) as c:
                s = c.streams.video[0]
                s.thread_type = "AUTO"
                h = round(s.height * width / s.width / 2) * 2
                period, next_due, t0 = 1.0 / fps, 0.0, time.monotonic()
                for f in c.decode(s):
                    t = float(f.time)
                    if t < next_due:
                        continue
                    next_due = max(next_due + period, t - period)
                    lag = t - (time.monotonic() - t0)
                    if lag > 0:
                        time.sleep(lag)
                    elif lag < -1.0:
                        t0 = time.monotonic() - t
                    yield datetime.now(UTC), f.to_ndarray(width=width, height=h, format="rgb24")

    return frames


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cams", type=int, required=True)
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--fps", type=float, default=10)
    ap.add_argument("--clips", nargs="+", required=True)
    ap.add_argument("--scale", type=int, default=0, help="scale frames to this width before anything else")
    ap.add_argument("--warmup", type=float, default=20)
    ap.add_argument("--window", type=float, default=40)
    ap.add_argument("--triton", default="127.0.0.1:8001")
    ap.add_argument("--prefilter", action="store_true", help="CPU motion prefilter on (AG_PREFILTER_* tune it)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    if a.scale:
        W.frames = scaled_frames(a.scale)
    det = TimedDetector(a.triton)
    bus, tz = Publisher(None), ZoneInfo("America/New_York")
    # each simulated camera gets the cameras.yaml zones of the camera its clip came from (cam1.mp4 -> cam1)
    zones = {c.id: c.zones for c in config.load().cameras}
    ps = PrefilterSettings.from_env()
    workers = []
    for i in range(a.cams):
        n = a.first + i
        clip = a.clips[n % len(a.clips)]
        src = next((cid for cid in zones if Path(clip).stem.startswith(cid)), None)
        cam = Camera(f"sim{n:03d}", f"Sim {n}", "eo", clip, zones[src] if src else [FULL_FRAME])
        workers.append(W.CameraWorker(cam, a.fps, bus, 80, det, tz, MotionPrefilter(ps) if a.prefilter else None))
    for w in workers:  # real cameras aren't phase-locked; don't start them on the same frame
        threading.Timer(random.uniform(0, 2), w.start).start()

    time.sleep(a.warmup)
    f0, c0, n0, e0, t0 = [w.frame_seq for w in workers], time.process_time(), len(det.ms), \
        sum(w.det_errors for w in workers), time.monotonic()
    time.sleep(a.window)
    dt = time.monotonic() - t0
    lat = sorted(det.ms[n0:])
    pct = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 1) if lat else None
    print(json.dumps({
        "cams": a.cams, "fps_per_cam": [round((w.frame_seq - f) / dt, 2) for w, f in zip(workers, f0)],
        "cpu_cores": round((time.process_time() - c0) / dt, 3), "calls": len(lat),
        "det_p50": pct(0.5), "det_p95": pct(0.95), "det_p99": pct(0.99),
        "det_errors": sum(w.det_errors for w in workers) - e0,
        "size": workers[0].size,
        "skipped_pct": round(sum(w.prefilter.skipped for w in workers) * 100 /
                             max(1, sum(w.prefilter.seen for w in workers)), 1) if a.prefilter else None,
    }), flush=True)
    sys.stdout.flush()
    import os
    os._exit(0)  # camera threads never end; don't wait for them


if __name__ == "__main__":
    main()
