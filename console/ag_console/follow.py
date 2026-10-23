"""Following a person across cameras: link a new arrival to someone who just left a linked camera.

This is the logic `ag-correlate` (SCDF) will own, with the gallery in GemFire. Until then it runs in the
console and lives in memory. It never identifies anyone: a fingerprint is an appearance vector of the
clothes and build a camera saw, compared only with the few people who left a linked camera inside the
walking window, and dropped when that window has passed or the incident closes.

Match rule (eval/reid_threshold.md, calibrated on MEVID): the best candidate is linked when its cosine
similarity is at least AG_REID_THRESHOLD and beats the runner-up by AG_REID_MARGIN. Each person links at
most once in each direction. A link is a *possible* match; the console words it that way.
"""

from __future__ import annotations

import base64
import logging
import math
import os
import struct
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

log = logging.getLogger(__name__)
THRESHOLD = float(os.environ.get("AG_REID_THRESHOLD", "0.65"))
MARGIN = float(os.environ.get("AG_REID_MARGIN", "0.10"))
SLACK_S = 30.0  # keep a fingerprint this long past its longest walking window (late or reordered messages)


def _ts(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(v)


def _unit(b64: str) -> tuple[float, ...]:
    """512 float16 values from ag-vision, renormalised (float16 rounding). Plain Python: a few dot products
    per arrival don't justify numpy in the console."""
    raw = base64.b64decode(b64)
    v = struct.unpack(f"<{len(raw) // 2}e", raw)
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return tuple(x / n for x in v)


def _dot(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return math.fsum(x * y for x, y in zip(a, b))


@dataclass
class Seen:
    """One person on one camera, as the follower knows them. No identity, no face."""
    track_id: str
    cam_id: str
    cam_name: str
    fp: tuple[float, ...]
    first_seen: datetime
    last_seen: datetime
    ended: bool
    links: dict[str, tuple[float, float]]   # camera -> (min_s, max_s) walking window from here
    crop: bytes | None
    crops: int
    expires: float                           # monotonic
    prev: str | None = None                  # track this person was linked from
    next: str | None = None                  # track this person was linked to
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Handoff:
    handoff_id: str
    from_track: str
    from_cam: str
    from_cam_name: str
    to_track: str
    to_cam: str
    to_cam_name: str
    left_at: datetime        # last seen on the first camera
    arrived_at: datetime     # first seen on the second
    walk_s: float            # arrived - left (negative when the views overlap)
    similarity: float
    runner_up: float | None  # the next-best candidate's similarity, if there was one
    candidates: int
    from_crop: bytes | None
    to_crop: bytes | None

    def record(self) -> dict:
        """What is published and stored: no fingerprint, no crop."""
        return {"handoff_id": self.handoff_id, "from_track": self.from_track, "from_cam": self.from_cam,
                "to_track": self.to_track, "to_cam": self.to_cam, "left_at": self.left_at.isoformat(),
                "arrived_at": self.arrived_at.isoformat(), "walk_s": round(self.walk_s, 1),
                "similarity": round(self.similarity, 3),
                "runner_up": None if self.runner_up is None else round(self.runner_up, 3),
                "candidates": self.candidates, "linked_at": datetime.now(UTC).isoformat()}


class Follower:
    def __init__(self, on_link: Callable[[Handoff], None], threshold: float = THRESHOLD, margin: float = MARGIN,
                 clock: Callable[[], float] = time.monotonic):
        self.on_link, self.threshold, self.margin, self.clock = on_link, threshold, margin, clock
        self._lock = threading.Lock()
        self.gallery: dict[str, Seen] = {}
        self.received = self.links = 0

    def on_fingerprint(self, msg: dict) -> None:
        fp = _unit(msg["fingerprint"])
        links = {l["to"]: (float(l["min_s"]), float(l["max_s"])) for l in msg.get("links", [])}
        keep = max((hi for _, hi in links.values()), default=0.0) + SLACK_S
        crop = base64.b64decode(msg["crop_jpeg_b64"]) if msg.get("crop_jpeg_b64") else None
        made: list[Handoff] = []
        with self._lock:
            self.received += 1
            s = self.gallery.get(msg["track_id"])
            if s is None:
                s = Seen(msg["track_id"], msg["cam_id"], msg.get("cam_name", msg["cam_id"]), fp,
                         _ts(msg["first_seen"]), _ts(msg["last_seen"]), bool(msg.get("ended")), links, crop,
                         int(msg.get("crops", 0)), 0.0)
                self.gallery[s.track_id] = s
            else:  # the final fingerprint replaces the early one: more crops, the whole visit
                s.fp, s.last_seen, s.ended, s.links = fp, _ts(msg["last_seen"]), bool(msg.get("ended")), links
                s.crop, s.crops = crop or s.crop, int(msg.get("crops", s.crops))
            s.expires = self.clock() + keep
            # This person as an arrival; then, because their last_seen or fingerprint changed, anyone who
            # arrived elsewhere after them and is still unlinked.
            for arrival in [s] + [o for o in self.gallery.values()
                                  if o.prev is None and o.cam_id != s.cam_id and o.first_seen > s.first_seen]:
                if (h := self._match(arrival)) is not None:
                    made.append(h)
        for h in made:
            log.info("handoff %s -> %s (%.2f, %.0f s)", h.from_track, h.to_track, h.similarity, h.walk_s)
            self.on_link(h)

    def _match(self, b: Seen) -> Handoff | None:
        if b.prev is not None:
            return None
        cands = []
        for a in self.gallery.values():
            if a is b or a.cam_id == b.cam_id or a.next is not None or b.cam_id not in a.links:
                continue
            if a.first_seen >= b.first_seen:  # a came after b: b cannot have walked from a
                continue
            lo, hi = a.links[b.cam_id]
            gap = (b.first_seen - a.last_seen).total_seconds()
            if lo <= gap <= hi:
                cands.append((_dot(a.fp, b.fp), gap, a))
        if not cands:
            return None
        cands.sort(key=lambda c: -c[0])
        sim, gap, a = cands[0]
        runner = cands[1][0] if len(cands) > 1 else None
        if sim < self.threshold or (runner is not None and sim - runner < self.margin):
            return None
        a.next, b.prev = b.track_id, a.track_id
        self.links += 1
        return Handoff(str(uuid.uuid4()), a.track_id, a.cam_id, a.cam_name, b.track_id, b.cam_id, b.cam_name,
                       a.last_seen, b.first_seen, gap, sim, runner, len(cands), a.crop, b.crop)

    def expire(self) -> None:
        now = self.clock()
        with self._lock:
            for k in [k for k, s in self.gallery.items() if s.expires < now]:
                del self.gallery[k]

    def forget(self, track_ids) -> None:
        """The incident closed: its people's fingerprints go now, not at the end of the window."""
        with self._lock:
            for t in track_ids:
                self.gallery.pop(t, None)

    def view(self) -> dict:
        return {"held": len(self.gallery), "received": self.received, "links": self.links,
                "threshold": self.threshold, "margin": self.margin}
