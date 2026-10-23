"""Frame sources behind one interface: looped files (dev, demo fallback) and RTSP (tw-cams, DVR).

Both yield ``(captured_at_utc, rgb ndarray)`` sampled down to ``fps``. Files are paced to
real time and loop forever; RTSP reconnects with backoff.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import av
import numpy as np

log = logging.getLogger(__name__)
Frame = tuple[datetime, np.ndarray]
# Frames wider than this are scaled down as they are converted to RGB. The detector resizes to 576 anyway,
# and a raw 2K frame is 11 MB per Triton call: in the 2026-10-22 load test 2K cameras sent as-is timed
# out (12 s round trips), while the same cameras scaled to 1024 ran at full rate. eval/load/RESULTS.md.
MAX_WIDTH = int(os.environ.get("TW_MAX_WIDTH", "1024"))


def safe(url: str) -> str:
    """The URL with any user:password removed, for logs."""
    return re.sub(r"//[^/@]+@", "//***@", url)


def frames(url: str, fps: float, max_width: int | None = None) -> Iterator[Frame]:
    is_file = not url.startswith(("rtsp://", "rtsps://"))
    backoff = 1.0
    while True:
        try:
            yield from _read(url, fps, paced=is_file, max_width=max_width or MAX_WIDTH)
            backoff = 1.0  # file reached EOF cleanly: loop
        except (av.FFmpegError, OSError) as e:
            # FFmpeg repeats the full URL in its error text: mask both, or the camera password lands in the log
            log.warning("source %s: %s; retry in %.0fs", safe(url), safe(str(e)), backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 10)  # a camera that blips should be back within seconds


def _read(url: str, fps: float, paced: bool, max_width: int = MAX_WIDTH) -> Iterator[Frame]:
    opts = {"rtsp_transport": "tcp", "timeout": "5000000"} if not paced else {}  # FFmpeg 5+: `timeout`, in µs
    with av.open(url, options=opts, timeout=10) as c:
        stream = c.streams.video[0]
        stream.thread_type = "AUTO"
        period, next_due, t0 = 1.0 / fps, 0.0, time.monotonic()
        size = {}
        if stream.width and stream.width > max_width:
            size = {"width": max_width, "height": round(stream.height * max_width / stream.width / 2) * 2}
        for frame in c.decode(stream):
            t = float(frame.time) if frame.time is not None else time.monotonic() - t0
            if t < next_due:
                continue
            next_due = max(next_due + period, t - period)  # fixed cadence; don't burst after a stall
            if paced:
                lag = t - (time.monotonic() - t0)
                if lag > 0:
                    time.sleep(lag)
                elif lag < -1.0:  # stalled downstream: resume in real time, don't fast-forward the backlog
                    t0 = time.monotonic() - t
            yield datetime.now(UTC), frame.to_ndarray(format="rgb24", **size)  # scale + convert in one pass
