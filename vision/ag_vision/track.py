"""Single-camera tracker: IoU association with constant-velocity prediction (OC-SORT-style, simplified).

Our own implementation of the published idea; no third-party tracker code. Good enough for M2 at
5-10 fps; swap for a full OC-SORT / BoT-SORT (still our own code) if ID switches hurt the demo.
"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass, field

import numpy as np

from .detect import Detection


@dataclass
class Track:
    track_id: str
    box: np.ndarray              # x0, y0, x1, y1 (pixels)
    score: float
    velocity: np.ndarray = field(default_factory=lambda: np.zeros(4))
    hits: int = 1
    misses: int = 0
    first_seen: float = 0.0      # monotonic seconds
    last_seen: float = 0.0
    best_h: float = 0.0          # tallest box so far: drives the best crop for the VLM
    best_score: float = 0.0      # highest detector score so far: a zone policy can require a minimum
    state: dict = field(default_factory=dict)  # zone bookkeeping lives here

    @property
    def height(self) -> float:
        return float(self.box[3] - self.box[1])

    @property
    def foot(self) -> tuple[float, float]:
        """Bottom-centre: where the person stands, which is what a zone test should use."""
        return float((self.box[0] + self.box[2]) / 2), float(self.box[3])


def iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pairwise IoU, a: (N,4), b: (M,4) -> (N,M)."""
    x0 = np.maximum(a[:, None, 0], b[None, :, 0]); y0 = np.maximum(a[:, None, 1], b[None, :, 1])
    x1 = np.minimum(a[:, None, 2], b[None, :, 2]); y1 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
    area = lambda z: (z[:, 2] - z[:, 0]) * (z[:, 3] - z[:, 1])
    return inter / (area(a)[:, None] + area(b)[None, :] - inter + 1e-9)


class Tracker:
    def __init__(self, cam_id: str, iou_min: float = 0.2, max_misses: int = 15, min_hits: int = 3):
        self.cam_id, self.iou_min, self.max_misses, self.min_hits = cam_id, iou_min, max_misses, min_hits
        self.tracks: list[Track] = []
        self._seq = itertools.count(1)
        self._run = os.urandom(2).hex()  # ids stay unique across restarts: <cam>-<run>-<seq>

    def update(self, dets: list[Detection], now: float) -> tuple[list[Track], list[Track]]:
        """Returns (confirmed live tracks, tracks that ended this frame)."""
        for t in self.tracks:  # predict
            t.box = t.box + t.velocity
        boxes = np.array([[d.x0, d.y0, d.x1, d.y1] for d in dets]) if dets else np.zeros((0, 4))
        matched_t, matched_d = set(), set()
        if self.tracks and len(dets):
            m = iou(np.array([t.box for t in self.tracks]), boxes)
            for ti, di in sorted(np.argwhere(m >= self.iou_min), key=lambda p: -m[p[0], p[1]]):
                if ti in matched_t or di in matched_d:
                    continue
                t, b = self.tracks[ti], boxes[di]
                t.velocity = 0.5 * t.velocity + 0.5 * (b - (t.box - t.velocity))
                t.box, t.score, t.hits, t.misses, t.last_seen = b, dets[di].score, t.hits + 1, 0, now
                t.best_h = max(t.best_h, t.height)
                t.best_score = max(t.best_score, t.score)
                matched_t.add(ti); matched_d.add(di)
        for ti, t in enumerate(self.tracks):
            if ti not in matched_t:
                t.misses += 1
                t.velocity *= 0.5
        for di, d in enumerate(dets):
            if di not in matched_d:
                b = boxes[di]
                self.tracks.append(Track(f"{self.cam_id}-{self._run}-{next(self._seq):05d}", b, d.score,
                                         first_seen=now, last_seen=now, best_h=float(b[3] - b[1]),
                                         best_score=d.score))
        ended = [t for t in self.tracks if t.misses > self.max_misses]
        self.tracks = [t for t in self.tracks if t.misses <= self.max_misses]
        live = [t for t in self.tracks if t.hits >= self.min_hits and t.misses == 0]
        return live, [t for t in ended if t.hits >= self.min_hits]
