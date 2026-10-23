"""CPU motion prefilter: skip the GPU on frames where nothing in the picture changed.

Off unless TW_PREFILTER=on (or `prefilter: on` on a camera). No model: the frame is shrunk to about
160 px of green channel (a luminance proxy), compared with a slowly learned background, and the
changed pixels are counted. It only ever removes GPU work, never an alarm decision:

- anything changed (wind, headlights, a person) -> the frame goes to the detector as usual;
- someone is being tracked -> every frame goes to the detector, so a person standing still is kept;
- every `heartbeat_s` a frame goes to the detector regardless (a safety net for the gate itself);
- only motion in or near a zone counts (its box grown by `margin` of the frame each way, so a person is
  tracked before they reach a fence line); exclusion zones are ignored, as their detections are dropped.
"""

from __future__ import annotations

import math
import os
import time
from collections import deque
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw

from .zones import Zone


@dataclass(frozen=True)
class PrefilterSettings:
    width: int = 160          # analysis width in pixels
    threshold: float = 15.0   # brightness change (0-255) that counts as a changed pixel
    min_pixels: int = 4       # changed pixels needed to call it motion (a far person is only a few)
    heartbeat_s: float = 2.0  # longest gap between detector runs, motion or not
    learn: float = 0.05       # background learning rate per frame
    margin: float = 0.15      # how far around each zone motion counts, as a share of the frame; 1 = everywhere

    @classmethod
    def from_env(cls) -> PrefilterSettings:
        e = os.environ.get
        return cls(int(e("TW_PREFILTER_WIDTH", cls.width)), float(e("TW_PREFILTER_THRESHOLD", cls.threshold)),
                   int(e("TW_PREFILTER_MIN_PIXELS", cls.min_pixels)),
                   float(e("TW_PREFILTER_HEARTBEAT_S", cls.heartbeat_s)), float(e("TW_PREFILTER_LEARN", cls.learn)),
                   float(e("TW_PREFILTER_MARGIN", cls.margin)))


def enabled_by_env() -> bool:
    return os.environ.get("TW_PREFILTER", "off").strip().lower() in ("on", "1", "true", "yes")


class MotionPrefilter:
    def __init__(self, s: PrefilterSettings):
        self.s = s
        self._bg: np.ndarray | None = None
        self._mask: np.ndarray | None = None   # True where motion counts: near a zone, not in an exclusion
        self._mask_key: tuple | None = None
        self._last_run = 0.0
        self._recent: deque[bool] = deque(maxlen=200)  # True = sent to the detector
        self.seen = self.skipped = 0
        self.ms = 0.0
        self.motion_px = 0

    def _small(self, rgb: np.ndarray) -> np.ndarray:
        h, w = rgb.shape[:2]
        k = max(1, math.ceil(w / self.s.width))
        g = rgb[: h - h % k, : w - w % k, 1].astype(np.float32)
        return g.reshape(g.shape[0] // k, k, g.shape[1] // k, k).mean(axis=(1, 3))

    def _region(self, shape: tuple[int, int], zones: list[Zone]) -> np.ndarray:
        key = (shape, tuple((z.kind, tuple(z.polygon)) for z in zones))
        if key != self._mask_key:
            h, w = shape
            watched = [z for z in zones if z.kind != "exclusion"]
            m = self.s.margin
            img = Image.new("1", (w, h), 1 if not watched or m >= 1 else 0)
            d = ImageDraw.Draw(img)
            if watched and m < 1:
                for z in watched:
                    xs, ys = [x for x, _ in z.polygon], [y for _, y in z.polygon]
                    d.rectangle([(min(xs) - m) * w, (min(ys) - m) * h, (max(xs) + m) * w, (max(ys) + m) * h], fill=1)
            for z in zones:
                if z.kind == "exclusion":
                    d.polygon([(x * w, y * h) for x, y in z.polygon], fill=0)
            self._mask, self._mask_key = np.array(img, dtype=bool), key
        return self._mask

    def wants(self, rgb: np.ndarray, zones: list[Zone], tracking: bool, now: float | None = None) -> bool:
        """Should this frame go to the detector? Always learns the background, whatever the answer."""
        t0 = time.perf_counter()
        now = time.monotonic() if now is None else now
        g = self._small(rgb)
        if self._bg is None or self._bg.shape != g.shape:
            self._bg, moved = g.copy(), self.s.min_pixels  # first frame: no background yet, detect
        else:
            # compare after removing the overall brightness shift, so a cloud or auto-exposure isn't motion
            diff = np.abs((g - g.mean()) - (self._bg - self._bg.mean()))
            changed = diff > self.s.threshold
            mask = self._region(g.shape, zones)
            moved = int(np.count_nonzero(changed & mask))
            self._bg += self.s.learn * (g - self._bg)
        self.motion_px = moved
        run = tracking or moved >= self.s.min_pixels or now - self._last_run >= self.s.heartbeat_s
        if run:
            self._last_run = now
        self.seen += 1
        self.skipped += not run
        self._recent.append(run)
        self.ms = 0.9 * self.ms + 0.1 * (time.perf_counter() - t0) * 1000
        return run

    def view(self) -> dict:
        r = self._recent
        return {"on": True, "skipped_pct": round(100 * (1 - sum(r) / len(r)), 1) if r else 0.0,
                "ms": round(self.ms, 2), "frames": self.seen, "skipped": self.skipped}
