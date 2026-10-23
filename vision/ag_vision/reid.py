"""Appearance fingerprints for following a person across cameras (OSNet-AIN on Triton). Never identity.

Only cameras named in a `links` entry of cameras.yaml take part. While a person is tracked, a few tight
crops are kept from the camera's own picture (cam6/cam7 run at 1280 px, so a distant person still has
pixels). The fingerprint is the mean of the crops' fingerprints. It goes to the console twice: early,
once there are a few crops, so a new arrival can be linked while they are still in view; and final, when
the track ends. Fingerprints travel on a short-lived classic queue (ag.reid), never on a stream and never
into Greenplum, and the console drops them once the walking window has passed or the incident closes.
"""

from __future__ import annotations

import base64
import logging
import os
import queue
import threading
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from .detect import Detector

log = logging.getLogger(__name__)
H, W = 256, 128
BATCH = 8                 # the Triton model takes exactly 8 crops; fewer are padded
EARLY_AT = 3              # crops before the early fingerprint
SAMPLE_EVERY_S = 0.4      # spread crops over the track instead of 8 near-identical frames
MIN_H = float(os.environ.get("AG_REID_MIN_H", "48"))  # px; smaller people give fingerprints of noise
OVERLAP = 0.3             # skip a crop when another person's box covers this much of it


def enabled_by_env() -> bool:
    return os.environ.get("AG_REID", "on").strip().lower() in ("on", "1", "true", "yes")


@dataclass(frozen=True)
class Link:
    """A person who leaves this camera can reach `to` within `walk_s` seconds (negative: views overlap)."""
    to: str
    min_s: float
    max_s: float


@dataclass
class Sample:
    h: float
    edge: bool            # box touches the picture edge: probably a partial body
    crop: np.ndarray      # uint8 256x128x3


@dataclass
class Samples:
    items: list[Sample] = field(default_factory=list)
    last_t: float = -1e9
    early_sent: bool = False


def _cover(a: np.ndarray, b: np.ndarray) -> float:
    """Fraction of box a covered by box b."""
    iw = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    ih = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return iw * ih / max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))


class CropBook:
    """Per camera: up to 8 crops per track, the tallest kept, whole bodies preferred."""

    def __init__(self):
        self.tracks: dict[str, Samples] = {}

    def offer(self, track_id: str, box: np.ndarray, others: list[np.ndarray], rgb: np.ndarray, now: float) -> int:
        s = self.tracks.setdefault(track_id, Samples())
        h_img, w_img = rgb.shape[:2]
        x0, y0, x1, y1 = (float(v) for v in box)
        x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(float(w_img), x1), min(float(h_img), y1)
        h = y1 - y0
        if h < MIN_H or x1 - x0 < 4 or now - s.last_t < SAMPLE_EVERY_S:
            return len(s.items)
        if any(_cover(box, o) > OVERLAP for o in others):  # two people in one crop: a mixed fingerprint
            return len(s.items)
        edge = x0 <= 2 or y0 <= 2 or x1 >= w_img - 2 or y1 >= h_img - 2
        crop = np.asarray(Image.fromarray(rgb[int(y0):int(y1), int(x0):int(x1)]).resize((W, H), Image.BILINEAR))
        s.items.append(Sample(h, edge, crop))
        s.last_t = now
        if len(s.items) > BATCH:  # drop the worst: partial bodies first, then the smallest
            s.items.remove(min(s.items, key=lambda x: (not x.edge, x.h)))
        return len(s.items)

    def crops(self, track_id: str) -> list[np.ndarray]:
        s = self.tracks.get(track_id)
        return [x.crop for x in s.items] if s else []

    def pop(self, track_id: str) -> list[np.ndarray]:
        s = self.tracks.pop(track_id, None)
        return [x.crop for x in s.items] if s else []


class Embedder(Detector):
    """The Detector's channel handling (own connection, deadline, rebuild on stall), a different model."""

    def __init__(self, url: str, timeout_s: float = 10):
        super().__init__(url, model="osnet_ain", timeout_s=timeout_s)

    def _connect(self):
        # This channel sits idle between tracks, and an idle channel that keeps pinging gets GOAWAY
        # "too_many_pings" from Triton: ping only while a call is open, and let the deadline catch stalls.
        opts = [("grpc.max_send_message_length", 2**31 - 1), ("grpc.max_receive_message_length", 2**31 - 1),
                ("grpc.keepalive_time_ms", 10_000), ("grpc.keepalive_timeout_ms", 5_000),
                ("grpc.keepalive_permit_without_calls", 0), ("grpc.use_local_subchannel_pool", 1)]
        return self._tg.InferenceServerClient(self._target, channel_args=opts)

    def warmup(self) -> None:
        try:
            self._send(np.zeros((BATCH, H, W, 3), np.uint8), timeout=120)
        except Exception as e:
            log.warning("re-ID warm-up failed: %s", e)

    def _send(self, x: np.ndarray, timeout: float | None = None) -> np.ndarray:
        inp = self._tg.InferInput("crops", list(x.shape), "UINT8")
        inp.set_data_from_numpy(x)
        out = [self._tg.InferRequestedOutput("fingerprint")]
        if timeout:
            return self._client.infer(self.model, [inp], outputs=out, client_timeout=timeout).as_numpy("fingerprint")
        return self._infer([inp], out).as_numpy("fingerprint")

    def __call__(self, crops: list[np.ndarray]) -> np.ndarray:
        """Mean of the crops' unit fingerprints, renormalised (the rule eval/reid_threshold.py calibrated)."""
        crops = crops[:BATCH]
        x = np.zeros((BATCH, H, W, 3), np.uint8)
        x[:len(crops)] = np.stack(crops)
        f = self._send(x)[:len(crops)].mean(axis=0)
        return f / max(1e-12, float(np.linalg.norm(f)))


class Fingerprinter(threading.Thread):
    """One thread for all cameras: embedding happens off the camera threads, and only a few times a minute."""

    def __init__(self, url: str, publish):
        super().__init__(name="reid", daemon=True)
        self.embed, self.publish = Embedder(url), publish
        self._q: queue.Queue[tuple[dict, list[np.ndarray]]] = queue.Queue(maxsize=200)
        self.sent = self.errors = 0

    def ready(self) -> bool:
        return self.embed.ready()

    def submit(self, msg: dict, crops: list[np.ndarray]) -> None:
        try:
            self._q.put_nowait((msg, crops))
        except queue.Full:
            log.warning("re-ID queue full; %s not fingerprinted", msg["track_id"])

    def run(self) -> None:
        self.embed.warmup()
        while True:
            msg, crops = self._q.get()
            try:
                f = self.embed(crops)
            except Exception as e:  # Triton down: following pauses, alarms carry on
                self.errors += 1
                if self.errors % 20 == 1:
                    log.warning("re-ID: %s", e)
                continue
            msg["crops"] = len(crops)
            msg["fingerprint"] = base64.b64encode(f.astype(np.float16).tobytes()).decode()
            self.publish(f"reid.{msg['cam_id']}", msg)
            self.sent += 1
