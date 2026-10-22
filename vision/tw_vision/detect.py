"""Person detection via Triton (RF-DETR). No model code runs here: only the request and box decoding.

The A100 (or the dev workstation GPU) serves the model; this module sends one raw uint8 frame
over gRPC, gets boxes back, and keeps COCO class 1 (person). Resize and normalisation are in the
model graph (inference/tools/add_preprocess.py). The gRPC client is safe to share across threads.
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


def grpc_target(url: str) -> str:
    """TRITON_URL may be given as http://host:8000 (docs, curl) or host:8001; gRPC wants host:8001."""
    hostport = url.split("://", 1)[-1].rstrip("/")
    host, _, port = hostport.partition(":")
    return f"{host}:{8001 if port in ('', '8000') else port}"


class Detector:
    def __init__(self, url: str, model: str = "rfdetr", threshold: float = 0.35, timeout_s: float = 10):
        import tritonclient.grpc as tg

        self._tg = tg
        self._client = tg.InferenceServerClient(grpc_target(url))
        # The first call after a cold start can take minutes while TensorRT builds its engine:
        # warm up with a long timeout, then steady-state calls are ~tens of ms.
        self.model, self.threshold, self.timeout_s = model, threshold, timeout_s

    def ready(self) -> bool:
        try:
            return self._client.is_model_ready(self.model)
        except Exception:
            return False

    def __call__(self, rgb: np.ndarray) -> list[Detection]:
        h, w = rgb.shape[:2]
        x = np.ascontiguousarray(rgb[None], dtype=np.uint8)
        inp = self._tg.InferInput("frame", list(x.shape), "UINT8")
        inp.set_data_from_numpy(x)
        out = [self._tg.InferRequestedOutput(n) for n in ("dets", "labels")]
        res = self._client.infer(self.model, [inp], outputs=out, client_timeout=self.timeout_s)
        dets, logits = res.as_numpy("dets")[0], res.as_numpy("labels")[0]
        scores = 1.0 / (1.0 + np.exp(-logits[:, PERSON]))
        keep = scores >= self.threshold
        return [
            Detection((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h, float(s))
            for (cx, cy, bw, bh), s in zip(dets[keep], scores[keep])
        ]
