"""One thread per camera: read frames, (later) detect + track + zones, keep the latest JPEG, report health."""

from __future__ import annotations

import io
import logging
import threading
import time
from datetime import UTC, datetime

from PIL import Image

from .bus import Publisher
from .config import Camera
from .sources import frames

log = logging.getLogger(__name__)
HEALTH_EVERY_S = 5.0


class CameraWorker(threading.Thread):
    def __init__(self, cam: Camera, fps: float, bus: Publisher, jpeg_quality: int):
        super().__init__(name=cam.id, daemon=True)
        self.cam, self.fps, self.bus, self.q = cam, fps, bus, jpeg_quality
        self.jpeg: bytes | None = None
        self.frame_seq = 0
        self.last_frame_at: datetime | None = None
        self.size: tuple[int, int] | None = None
        self.new_frame = threading.Condition()
        self._fps_window: list[float] = []

    @property
    def measured_fps(self) -> float:
        w = self._fps_window
        return (len(w) - 1) / (w[-1] - w[0]) if len(w) > 1 and w[-1] > w[0] else 0.0

    def status(self) -> dict:
        age = (datetime.now(UTC) - self.last_frame_at).total_seconds() if self.last_frame_at else None
        return {
            "cam": self.cam.id, "name": self.cam.name, "mode": self.cam.mode,
            "state": "live" if age is not None and age < 3 else "stale" if age is not None else "connecting",
            "fps": round(self.measured_fps, 1), "frame_seq": self.frame_seq,
            "size": self.size, "last_frame_at": self.last_frame_at,
        }

    def run(self) -> None:
        next_health = 0.0
        for captured_at, rgb in frames(self.cam.url, self.fps):
            buf = io.BytesIO()
            Image.fromarray(rgb).save(buf, "JPEG", quality=self.q)
            with self.new_frame:
                self.jpeg, self.last_frame_at = buf.getvalue(), captured_at
                self.size, self.frame_seq = (rgb.shape[1], rgb.shape[0]), self.frame_seq + 1
                self.new_frame.notify_all()
            now = time.monotonic()
            self._fps_window = [t for t in self._fps_window if now - t < 5] + [now]
            if now >= next_health:
                self.bus.publish(f"health.{self.cam.id}", self.status())
                next_health = now + HEALTH_EVERY_S
