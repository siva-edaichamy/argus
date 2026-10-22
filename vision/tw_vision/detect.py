"""Person detection via Triton (RF-DETR). No model code runs here: only pre/post-processing.

The A100 (or the dev workstation GPU) serves the model; this module sends one frame,
gets boxes back, and keeps COCO class 1 (person).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)
PERSON = 1  # COCO-91 category id


@dataclass(frozen=True)
class Detection:
    x0: float
    y0: float
    x1: float
    y1: float
    score: float

    @property
    def height(self) -> float:
        return self.y1 - self.y0


class Detector:
    def __init__(self, url: str, model: str = "rfdetr", threshold: float = 0.35):
        import tritonclient.http as th

        self._th = th
        self._client = th.InferenceServerClient(url.removeprefix("http://").removeprefix("https://"),
                                                connection_timeout=5, network_timeout=10)
        self.model, self.threshold = model, threshold

    def ready(self) -> bool:
        try:
            return self._client.is_model_ready(self.model)
        except Exception:
            return False

    def __call__(self, rgb: np.ndarray) -> list[Detection]:
        h, w = rgb.shape[:2]
        x = np.ascontiguousarray(rgb[None], dtype=np.uint8)  # resize + normalise happen in the model graph
        inp = self._th.InferInput("frame", list(x.shape), "UINT8")
        inp.set_data_from_numpy(x, binary_data=True)
        out = [self._th.InferRequestedOutput(n, binary_data=True) for n in ("dets", "labels")]
        res = self._client.infer(self.model, [inp], outputs=out)
        dets, logits = res.as_numpy("dets")[0], res.as_numpy("labels")[0]
        scores = 1.0 / (1.0 + np.exp(-logits[:, PERSON]))
        keep = scores >= self.threshold
        found = []
        for (cx, cy, bw, bh), s in zip(dets[keep], scores[keep]):
            found.append(Detection((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h, float(s)))
        return found
