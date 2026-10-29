"""ag-vision HTTP surface: health, camera status, MJPEG per camera (CF routes HTTP only, so no WebRTC).

    uv run uvicorn ag_vision.app:app --port 8090
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse

from . import config
from .bus import ConfigListener, Publisher
from .detect import Detector
from .prefilter import MotionPrefilter
from .reid import Fingerprinter
from .worker import CameraWorker
from .zones import Policy, Zone

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
workers: dict[str, CameraWorker] = {}
fingerprinter: Fingerprinter | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global fingerprinter
    s = config.load()
    bus = Publisher(s.rabbit_uri)
    if s.triton_url:
        warm = Detector(s.triton_url, threshold=s.det_threshold)
        warm.warmup()
        logging.getLogger(__name__).info("Triton %s ready=%s", s.triton_url, warm.ready())
        warm._close_quietly(warm._client)  # left open and idle, its keepalive pings earn a GOAWAY from Triton
    if s.reid and s.triton_url and any(c.links for c in s.cameras):
        fingerprinter = Fingerprinter(s.triton_url, bus.publish)
        fingerprinter.start()
    for cam in s.cameras:
        on = s.prefilter if cam.prefilter is None else cam.prefilter
        # One Triton connection per camera, as on CF (one instance per camera). Seven cameras sharing one
        # gRPC channel stalled every minute or two (2026-10-23); five had stalled about once an hour.
        detector = Detector(s.triton_url, threshold=s.det_threshold) if s.triton_url else None
        w = CameraWorker(cam, s.fps, bus, s.jpeg_quality, detector, s.site_tz,
                         MotionPrefilter(s.prefilter_settings) if on else None, fingerprinter, s.clip_buffer_s)
        workers[cam.id] = w
        w.start()
    if s.rabbit_uri:
        ConfigListener(s.rabbit_uri, apply_config).start()
    logging.getLogger(__name__).info("following people across: %s",
                                     ", ".join(c for c, w in workers.items() if w.reid) or "no cameras")
    logging.getLogger(__name__).info("CPU prefilter on for: %s",
                                     ", ".join(c for c, w in workers.items() if w.prefilter) or "none")
    yield


def apply_config(msg: dict) -> None:
    """{"version": n, "cameras": {cam_id: [zone, ...]}} from the console; enabled zones only, policies resolved."""
    for cam_id, zones in msg.get("cameras", {}).items():
        if (w := workers.get(cam_id)) is None:
            continue
        built = []
        for z in zones:
            p = z.get("policy") or {}
            built.append(Zone(z["zone_id"], z["name"], [tuple(pt) for pt in z["points"]], kind=z["kind"],
                              direction=int(z.get("direction", 1)), version=int(z.get("version", 1)),
                              policy=Policy(p.get("policy_id", "none"), p.get("name", ""),
                                            p.get("schedule") or {"mode": "always"}, float(p.get("dwell_s", 1.0)),
                                            float(p.get("min_height_px", 0)), float(p.get("min_score", 0)))))
        w.apply_zones(built, msg.get("version", "?"))


app = FastAPI(title="ag-vision", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])


def _worker(cam: str) -> CameraWorker:
    if cam not in workers:
        raise HTTPException(404, f"unknown camera {cam}")
    return workers[cam]


@app.get("/health")
def health() -> Response:
    """503 when a camera thread died or stopped producing frames (a live thread can still be stuck)."""
    states = {w.cam.id: w.status()["state"] if w.is_alive() else "dead" for w in workers.values()}
    ok = bool(states) and all(s == "live" for s in states.values())
    return Response(json.dumps({"ok": ok, "cameras": states}), status_code=200 if ok else 503,
                    media_type="application/json")


@app.get("/cams")
def cams() -> list[dict]:
    return [w.status() for w in workers.values()]


@app.get("/cams/{cam}/tracks")
def tracks(cam: str) -> list[dict]:
    return _worker(cam).live_tracks


@app.get("/cams/{cam}/snapshot.jpg")
def snapshot(cam: str) -> Response:
    w = _worker(cam)
    if w.jpeg is None:
        raise HTTPException(503, "no frame yet")
    return Response(w.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/cams/{cam}/crops/{track_id}.jpg")
def enter_crop(cam: str, track_id: str) -> Response:
    """The crop of a zone `enter` (the event carries only `crop: true`). 404 once it has expired."""
    if (jpg := _worker(cam).enter_crop(track_id)) is None:
        raise HTTPException(404, "no crop (expired or never taken)")
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/cams/{cam}/clip.mp4")
def clip(cam: str, start: float, end: float) -> Response:
    """The camera's own video for [start, end] (epoch seconds), cut from the rolling buffer. Only the console
    asks, once triage says an alarm needs review; 410 when the start has already left the buffer."""
    w = _worker(cam)
    if w.clips is None:
        raise HTTPException(404, "clips are off (AG_CLIP_BUFFER_S=0)")
    if not 0 < end - start <= 120:
        raise HTTPException(400, "a clip is 0 to 120 s")
    data = w.clips.clip(start, end)
    if data is None:
        raise HTTPException(410, "not in the buffer")
    return Response(data, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/cams/{cam}/mjpeg")
def mjpeg(cam: str) -> StreamingResponse:
    w = _worker(cam)

    def parts() -> Iterator[bytes]:
        seen = -1
        while True:
            with w.new_frame:
                w.new_frame.wait_for(lambda: w.frame_seq != seen, timeout=5)
                jpeg, seen = w.jpeg, w.frame_seq
            if jpeg:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"

    return StreamingResponse(parts(), media_type="multipart/x-mixed-replace; boundary=frame")
