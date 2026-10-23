"""Person detection via Triton (RF-DETR). No model code runs here: only the request and box decoding.

The A100 (or the dev workstation GPU) serves the model; this module sends one raw uint8 frame
over gRPC, gets boxes back, and keeps COCO class 1 (person). Resize and normalisation are in the
model graph (inference/tools/add_preprocess.py). The gRPC client is safe to share across threads.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)
PERSON = 1  # COCO-91 category id
# Every frame is sent at the model's own input size. The graph resizes to 576x576 anyway, and Triton's
# TensorRT engine is rebuilt whenever it sees a new frame size: with 704x480 and 1280x720 cameras mixed,
# calls stalled behind rebuilds and the gRPC client wedged (2026-10-23). One size: no rebuilds, ~1 MB a call.
SEND = int(os.environ.get("AG_DET_SIZE", "576"))  # 0 = send frames as they are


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


class DetectorStalled(TimeoutError):
    """The call outlived its deadline; the channel has been rebuilt."""


class Detector:
    def __init__(self, url: str, model: str = "rfdetr", threshold: float = 0.35, timeout_s: float = 10):
        import tritonclient.grpc as tg

        self._tg, self._target = tg, grpc_target(url)
        # The first call after a cold start can take minutes while TensorRT builds its engine:
        # warm up with a long timeout, then steady-state calls are ~tens of ms.
        self.model, self.threshold, self.timeout_s = model, threshold, timeout_s
        self._lock = threading.Lock()
        self._gen = 0
        self._client = self._connect()

    def _connect(self):
        # Keepalive pings notice a dead connection (laptop sleep, WSL port relay reset) instead of
        # waiting on it forever. Seen 2026-10-22: blocking infer() ignored client_timeout and all
        # five camera threads hung for hours on one wedged channel.
        # use_local_subchannel_pool: gRPC otherwise shares one TCP connection between every channel to the
        # same address in the process, so a "rebuilt" channel reused the stuck connection and all cameras
        # stayed wedged while a fresh process got answers in 0.1 s (2026-10-23). Now each channel, and each
        # rebuild, opens its own connection.
        opts = [("grpc.max_send_message_length", 2**31 - 1), ("grpc.max_receive_message_length", 2**31 - 1),
                ("grpc.keepalive_time_ms", 10_000), ("grpc.keepalive_timeout_ms", 5_000),
                ("grpc.keepalive_permit_without_calls", 1), ("grpc.http2.max_pings_without_data", 0),
                ("grpc.use_local_subchannel_pool", 1)]
        return self._tg.InferenceServerClient(self._target, channel_args=opts)

    def _reset(self, gen: int) -> None:
        """Rebuild the channel once per failure, however many threads saw it fail."""
        with self._lock:
            if gen != self._gen:
                return
            old, self._client, self._gen = self._client, self._connect(), self._gen + 1
        log.warning("Triton %s: channel rebuilt (generation %d)", self._target, self._gen)
        # close() waits for the wedged channel's calls to drain and can block forever (seen 2026-10-22,
        # all five camera threads stuck here). Close it off the camera thread and never wait.
        threading.Thread(target=self._close_quietly, args=(old,), name="grpc-close", daemon=True).start()

    @staticmethod
    def _close_quietly(client) -> None:
        try:
            client.close()
        except Exception:
            pass

    def warmup(self) -> None:
        """Calls at the send size with a long deadline, so TensorRT builds happen before the cameras start.
        Several at once, because Triton runs more than one copy of the model and each builds its own engine."""
        side = SEND or 576
        x = np.zeros((1, side, side, 3), np.uint8)

        def one() -> None:
            inp = self._tg.InferInput("frame", list(x.shape), "UINT8")
            inp.set_data_from_numpy(x)
            try:
                self._client.infer(self.model, [inp], client_timeout=600)
            except Exception as e:
                log.warning("Triton warm-up failed: %s", e)

        calls = [threading.Thread(target=one) for _ in range(4)]
        for t in calls:
            t.start()
        for t in calls:
            t.join()

    def ready(self) -> bool:
        try:
            return self._client.is_model_ready(self.model)
        except Exception:
            return False

    def _infer(self, inputs, outputs):
        """async_infer + our own wait, so the deadline holds even if gRPC's does not."""
        gen, client = self._gen, self._client
        done, box = threading.Event(), {}

        def cb(result, error):
            box["result"], box["error"] = result, error
            done.set()

        ctx = client.async_infer(self.model, inputs, cb, outputs=outputs, client_timeout=self.timeout_s)
        if not done.wait(self.timeout_s + 2):
            ctx.cancel()
            self._reset(gen)
            raise DetectorStalled(f"Triton call exceeded {self.timeout_s:.0f}s")
        if box["error"] is not None:
            if getattr(box["error"], "status", lambda: "")() in ("StatusCode.UNAVAILABLE", "StatusCode.DEADLINE_EXCEEDED"):
                self._reset(gen)
            raise box["error"]
        return box["result"]

    def __call__(self, rgb: np.ndarray) -> list[Detection]:
        h, w = rgb.shape[:2]
        if SEND and (h, w) != (SEND, SEND):  # boxes come back normalised, so scaling them uses h, w above
            rgb = np.asarray(Image.fromarray(rgb).resize((SEND, SEND), Image.BILINEAR))
        x = np.ascontiguousarray(rgb[None], dtype=np.uint8)
        inp = self._tg.InferInput("frame", list(x.shape), "UINT8")
        inp.set_data_from_numpy(x)
        out = [self._tg.InferRequestedOutput(n) for n in ("dets", "labels")]
        res = self._infer([inp], out)
        dets, logits = res.as_numpy("dets")[0], res.as_numpy("labels")[0]
        scores = 1.0 / (1.0 + np.exp(-logits[:, PERSON]))
        keep = scores >= self.threshold
        return [
            Detection((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h, float(s))
            for (cx, cy, bw, bh), s in zip(dets[keep], scores[keep])
        ]
