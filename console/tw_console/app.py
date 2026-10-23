"""tw-console: camera wall + alarm queue for the operator.

    uv run uvicorn tw_console.app:app --port 8095

Env: TW_RABBIT_URI (or a bound p.rabbitmq on CF), TW_VISION_URL (default http://127.0.0.1:8090).
The browser pulls MJPEG straight from tw-vision; this process serves state over SSE.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .alarms import AlarmBook
from .feeds import CameraStatus, EventConsumer

REPO = Path(__file__).resolve().parents[2]
UI = Path(__file__).resolve().parents[1] / "ui"
load_dotenv(REPO / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

book = AlarmBook()
VISION_URL = os.environ.get("TW_VISION_URL", "http://127.0.0.1:8090")
cams = CameraStatus(VISION_URL, every_s=0.5)  # drives the "person in view" highlight
consumer: EventConsumer | None = None


def _rabbit_uri() -> str | None:
    if uri := os.environ.get("TW_RABBIT_URI"):
        return uri
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "rabbitmq" in svc.get("tags", []) or svc.get("label") == "p.rabbitmq":
                return svc["credentials"]["uri"]
    return None


def _expiry() -> None:
    while True:
        threading.Event().wait(5)
        book.expire()


@asynccontextmanager
async def lifespan(_: FastAPI):
    global consumer
    cams.start()
    if uri := _rabbit_uri():
        consumer = EventConsumer(uri, book)
        consumer.start()
    else:
        log.warning("no RabbitMQ configured: the queue will stay empty")
    threading.Thread(target=_expiry, name="expiry", daemon=True).start()
    yield


app = FastAPI(title="tw-console", lifespan=lifespan)


def _state() -> dict:
    s = book.snapshot()
    s["cameras"] = cams.cams
    s["system"] = {"vision": cams.reachable, "bus": bool(consumer and consumer.connected)}
    return s


@app.get("/api/config")
def config() -> dict:
    return {"vision_url": VISION_URL}


@app.get("/api/state")
def state() -> dict:
    return _state()


@app.get("/api/stream")
async def stream() -> StreamingResponse:
    """Server-sent events: the full state (no images) whenever it changes, and a heartbeat every 2 s."""

    async def gen():
        seen, beat = None, 0.0
        while True:
            # resend on any alarm change, any change in who is in view, and a 2 s heartbeat (fps, liveness)
            sig = (book.version, tuple((c.get("cam"), c.get("tracks"), c.get("state")) for c in cams.cams))
            if sig != seen or beat >= 2.0:
                seen, beat = sig, 0.0
                yield f"data: {json.dumps(_state(), default=str)}\n\n"
            await asyncio.sleep(0.2)
            beat += 0.2

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/alarms/{alarm_id}/crop.jpg")
def crop(alarm_id: str) -> Response:
    if (jpg := book.crop(alarm_id)) is None:
        raise HTTPException(404)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/alarms/{alarm_id}/{action}")
def act(alarm_id: str, action: str) -> dict:
    if action not in ("ack", "clear"):
        raise HTTPException(404)
    try:
        return book.act(alarm_id, action)
    except KeyError:
        raise HTTPException(404, "no such alarm")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/")
def index() -> FileResponse:
    return FileResponse(UI / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/", StaticFiles(directory=UI), name="ui")
