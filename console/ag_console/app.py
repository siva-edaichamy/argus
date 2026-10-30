"""ag-console: camera wall + alarm queue for the security officer.

    uv run uvicorn ag_console.app:app --port 8095

Env: AG_RABBIT_URI (or a bound p.rabbitmq on CF), AG_VISION_URL (default http://127.0.0.1:8090; several, comma-separated, on CF),
AG_REID_THRESHOLD / AG_REID_MARGIN (the follower's match rule).
The browser gets frames through this process (/api/cams/{cam}/snapshot.jpg) and state over SSE.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import dash
from .agent import Agent, Briefing
from .alarms import AlarmBook
from .clips import ClipKeeper
from .db import pool
from .zones import Invalid, ZoneStore
from .feeds import CameraStatus, EventConsumer, HubLink, Publisher, ReidConsumer, alarm_history, rabbit_uri
from .follow import Follower
from .triage import Triage

REPO = Path(__file__).resolve().parents[2]
UI = Path(__file__).resolve().parents[1] / "ui"
load_dotenv(REPO / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

publisher: Publisher | None = None
def _alarm_change(action: str, rec: dict) -> None:
    if publisher:
        publisher.publish(f"alarm.{rec['alarm']['cam_id']}", rec)
    # triage looks a few seconds after the alarm (the stay has begun), and again when a handoff touches it
    if action in ("raised", "followed") and triage.is_alive():
        triage.request(rec["alarm"]["alarm_id"], 8.0 if action == "raised" else 2.0)


def _fetch_crop(cam: str, track: str) -> bytes | None:
    """An enter's crop from the ag-vision serving the camera (claim check: the event carries only a flag)."""
    try:
        with urllib.request.urlopen(f"{cams.url_for(cam)}/cams/{cam}/crops/{track}.jpg", timeout=3) as r:
            return r.read()
    except OSError as e:
        log.info("crop %s/%s: %s", cam, track, e)
        return None


book = AlarmBook(on_change=_alarm_change, on_close=lambda tracks: follower.forget(tracks), fetch_crop=_fetch_crop)


def _handoff(h) -> None:
    book.follow(h)
    if publisher:  # the record of the link (no fingerprint, no crop) goes to Greenplum via ag.handoffs
        publisher.publish(f"handoff.{h.to_cam}", h.record())


follower = Follower(_handoff)
VISION_URL = os.environ.get("AG_VISION_URL", "http://127.0.0.1:8090")
cams = CameraStatus(VISION_URL, every_s=0.5)  # drives the "person in view" highlight
consumer: EventConsumer | None = None
SITE = {"id": os.environ.get("AG_SITE_ID", ""), "name": os.environ.get("AG_SITE_NAME", "")}
hublink = HubLink(os.environ.get("AG_UPLINK_URL", ""))  # a site in a hub-and-spoke fleet; empty: standalone


zone_store = ZoneStore(lambda cfg: publisher and publisher.publish("config.zones", cfg))
ACTOR = "operator@console"  # no sign-in in the demo; the audit trail records this


def _zones_boot() -> None:
    """Seed zones from ag-vision's current ones on first run, then publish the stored config so ag-vision
    runs what Greenplum holds (also after a console restart)."""
    while not cams.cams:
        threading.Event().wait(1)
    try:
        if zone_store.seed(cams.cams):
            log.info("seeded zones from ag-vision")
        cfg = zone_store.publish()
        log.info("published zone config v%s", cfg["version"])
    except Exception as e:
        log.warning("zone boot failed: %s", e)


def _expiry() -> None:
    while True:
        threading.Event().wait(5)
        book.expire()
        follower.expire()


@asynccontextmanager
async def lifespan(_: FastAPI):
    global consumer, publisher
    cams.start()
    hublink.start()
    restored: list[str] = []
    if uri := rabbit_uri():
        try:  # before the consumer starts, so a new enter joins a restored open alarm
            restored = book.restore(alarm_history(uri))
            log.info("restored %d open alarms from ag.alarm-events", len(restored))
        except Exception as e:
            log.warning("could not restore alarms from ag.alarm-events: %s", e)
        publisher = Publisher(uri)
        publisher.start()
        consumer = EventConsumer(uri, book)
        consumer.start()
        ReidConsumer(uri, follower.on_fingerprint).start()
    else:
        log.warning("no RabbitMQ configured: the queue will stay empty")
    threading.Thread(target=_expiry, name="expiry", daemon=True).start()
    briefing.start()
    if agent.configured:
        triage.start()
        for a in book.snapshot()["alarms"]:  # a restored alarm not yet looked at still gets its look
            if a["alarm_id"] in restored and (a["triage"] or {}).get("status") != "done":
                triage.request(a["alarm_id"], 2.0)
    if pool.configured:
        threading.Thread(target=_zones_boot, name="zones-boot", daemon=True).start()
        clips.start()
    yield


app = FastAPI(title="ag-console", lifespan=lifespan)


def _state() -> dict:
    s = book.snapshot()
    s["cameras"] = cams.cams
    s["system"] = {"vision": cams.reachable, "bus": bool(consumer and consumer.connected)}
    s["clips_here"] = clips.local_ids()  # cut and playable at the site, stored in the lake or not yet
    if hublink.configured:
        s["hub"] = {k: hublink.status.get(k) for k in ("link", "down_for_s", "backlog", "simulated_outage")}
    return s


@app.get("/api/config")
def config() -> dict:
    # The browser gets video from the console, never from ag-vision directly: a viewer elsewhere (ngrok,
    # a CF route) can't reach ag-vision's address, and on CF the console is the only route anyway.
    # triage: whether new-alarm pop-ups wait for it (Routine gets none) or show at once
    return {"vision_url": "/api", "triage": triage.is_alive(), "site": SITE if SITE["id"] else None,
            "hub_link": hublink.configured}


@app.get("/api/hublink")
def hub_link() -> dict:
    if not hublink.configured:
        raise HTTPException(404, "not a site of a fleet")
    return hublink.status


@app.post("/api/hublink")
def hub_link_set(body: dict = Body(...)) -> dict:
    """The demo's switch: cut or restore this site's WAN link (ag-uplink stops sending; nothing else changes)."""
    if not hublink.configured:
        raise HTTPException(404, "not a site of a fleet")
    try:
        return hublink.set(bool(body.get("up")))
    except OSError as e:
        raise HTTPException(502, f"ag-uplink did not answer: {e}")


_frames: dict[str, tuple[float, bytes]] = {}
_frames_lock = threading.Lock()
FRAME_TTL_S = 0.05  # viewers of one camera share a frame fetched in the last 50 ms


@app.get("/api/cams/{cam}/snapshot.jpg")
def cam_frame(cam: str) -> Response:
    """The newest annotated frame of a camera, relayed from ag-vision."""
    if cam not in {c["cam"] for c in cams.cams}:  # only known cameras: the id goes into a URL
        raise HTTPException(404, f"unknown camera {cam}")
    now = time.monotonic()
    with _frames_lock:
        hit = _frames.get(cam)
    if not hit or now - hit[0] > FRAME_TTL_S:
        try:
            with urllib.request.urlopen(f"{cams.url_for(cam)}/cams/{cam}/snapshot.jpg", timeout=3) as r:
                hit = (now, r.read())
        except Exception as e:
            raise HTTPException(503, f"no frame from ag-vision: {e.__class__.__name__}")
        with _frames_lock:
            _frames[cam] = hit
    return Response(hit[1], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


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


@app.get("/api/alarms/{alarm_id}/trail/{handoff_id}.jpg")
def trail_crop(alarm_id: str, handoff_id: str) -> Response:
    """The other camera's view of a followed person; gone once the alarm is cleared."""
    if (jpg := book.trail_crop(alarm_id, handoff_id)) is None:
        raise HTTPException(404)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/alarms/{alarm_id}/triage/{verdict}")
def triage_verdict(alarm_id: str, verdict: str) -> dict:
    """The security officer agrees or disagrees with an alarm's triage (recorded in the audit trail)."""
    try:
        return book.triage_verdict(alarm_id, verdict, ACTOR)
    except KeyError:
        raise HTTPException(404, "no such alarm")
    except ValueError as e:
        raise HTTPException(409, str(e))


RESET_ACTOR = "demo-reset"  # the record keeps these clears apart, so response-time metrics leave them out


@app.post("/api/demo/reset")
def demo_reset() -> dict:
    """The demo's reset: clear every open alarm as `demo-reset`, restore a cut link, ask for a fresh briefing.
    Nothing is deleted: the clears are in the audit trail like any other, and the record keeps every alarm."""
    cleared = []
    for a in book.snapshot()["alarms"]:
        if a["state"] != "CLEARED":
            try:
                book.act(a["alarm_id"], "clear", by=RESET_ACTOR)
                cleared.append(a["alarm_id"])
            except (KeyError, ValueError):
                pass  # cleared meanwhile
    link = None
    if hublink.configured and hublink.status.get("simulated_outage"):
        try:
            link = hublink.set(True)
        except OSError as e:
            link = {"error": f"ag-uplink did not answer: {e}"}
    if agent.configured and pool.configured:
        briefing.refresh()
    log.info("demo reset: %d alarms cleared", len(cleared))
    return {"cleared": cleared, "link_restored": bool(link and not link.get("error")), "link": link}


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


def _live() -> dict:
    """The agent's view of right now: camera liveness and people in view, open alarms."""
    snap = book.snapshot()
    return {"cameras": [{"cam_id": c["cam"], "name": c["name"], "mode": c["mode"], "state": c["state"],
                         "people_in_view": c.get("tracks", 0)} for c in cams.cams],
            "open_alarms": [{**{k: a[k] for k in ("alarm_id", "cam_id", "cam_name", "state", "zones", "people",
                                                  "inside", "raised_at")},
                             "triage": (a.get("triage") or {}).get("priority")}  # advisory; None until triaged
                            for a in snap["alarms"] if a["state"] != "CLEARED"]}


agent = Agent(_live)
briefing = Briefing(agent, lambda: cams.cams, hub_ok=lambda: hublink.up)


def _zone_config() -> dict:
    try:
        return zone_store.config() if pool.configured else {}
    except Exception as e:  # Greenplum away: triage says less, it doesn't stop
        log.warning("triage: no zone config: %s", e)
        return {}


def _frame(cam: str) -> bytes | None:
    try:
        with urllib.request.urlopen(f"{cams.url_for(cam)}/cams/{cam}/snapshot.jpg", timeout=3) as r:
            return r.read()
    except OSError:
        return None


triage = Triage(lambda: agent.cfg, book, _zone_config, _frame, hub_ok=lambda: hublink.up)
clips = ClipKeeper(book, cams.url_for, triage.is_alive, lambda: hublink.up)


@app.get("/api/alarms/{alarm_id}/clip.mp4")
def alarm_clip(alarm_id: str) -> Response:
    """The alarm's clip: from the site's memory if it is still here (just cut, waiting for the link, or played
    lately), else read back from the data lake (HDFS, through Greenplum)."""
    data = clips.local(alarm_id)
    if data is None:
        _gp()
        data = clips.video(alarm_id)
    if data is None:
        raise HTTPException(404, "no clip stored for this alarm")
    return Response(data, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})


def _gp():
    if not pool.configured:
        raise HTTPException(503, "Greenplum is not configured")
    if not hublink.up:  # the record is kept at the operations centre; alarms here carry on regardless
        raise HTTPException(503, "The site's link to the operations centre is down. Alarms here are unaffected; "
                                 "the record is available when the link returns.")


def _minutes(m: int) -> int:
    return max(5, min(int(m), 7 * 1440))


@app.get("/api/dash/summary")
def dash_summary(minutes: int = 60) -> dict:
    _gp()
    m = _minutes(minutes)
    return dash.site(m)


@app.get("/api/dash/camera/{cam_id}")
def dash_camera(cam_id: str, minutes: int = 60) -> dict:
    _gp()
    if cam_id not in {c["cam"] for c in cams.cams}:
        raise HTTPException(404, "unknown camera")
    return dash.camera(cam_id, _minutes(minutes))


_stack_cache: dict = {"at": 0.0, "rows": {}}


@app.get("/api/stack")
def stack() -> dict:
    """Live counts for the Stack view. Table counts are cached 10 s (Greenplum count(*) is a full scan)."""
    import time as _t
    if pool.configured and _t.monotonic() - _stack_cache["at"] > 10:
        try:
            r = pool.rows("""SELECT (SELECT count(*) FROM ag_bronze.zone_event) AS zone_events,
                                    (SELECT count(*) FROM ag_silver.track) AS tracks,
                                    (SELECT count(*) FROM ag_silver.alarm) AS alarms,
                                    (SELECT count(*) FROM ag_silver.alarm_audit) + (SELECT count(*) FROM ag_silver.zone_audit) AS audit,
                                    (SELECT count(*) FROM ag_silver.zone WHERE NOT retired) AS zones,
                                    (SELECT count(*) FROM ag_silver.zone_policy WHERE NOT retired) AS policies,
                                    (SELECT count(*) FROM ag_silver.handoff) AS handoffs,
                                    (SELECT count(DISTINCT alarm_id) FROM ag_gold.triage_run) AS triaged,
                                    (SELECT count(*) FROM ag_silver.alarm_audit WHERE action = 'clip_stored') AS clips,
                                    (SELECT count(*) FROM ag_gold.triage_verdict) AS judged,
                                    (SELECT count(*) FROM ag_gold.triage_verdict WHERE verdict = 'agree') AS agreed""")[0]
            _stack_cache.update(at=_t.monotonic(), rows=r)
        except Exception as e:
            log.warning("stack counts: %s", e)
    return {"rows": _stack_cache["rows"], "events_seen": book.events_seen,
            "agent": {"model": agent.cfg["model"], "questions": agent.asked, "tool_calls": agent.tool_calls},
            "follow": follower.view(),
            "triage": {"runs": triage.runs, "on": triage.is_alive()},
            "hub": {k: hublink.status.get(k) for k in ("link", "backlog", "sent")} if hublink.configured else None,
            "clips": {"on": clips.on, "stored": clips.stored, "held": len(clips._held), "uploading": clips.uploading, "missed": clips.missed,
                      "failed": clips.errors, "last_error": clips.last_error},
            "egress": {"cloud_calls": 0, "bytes": 0}}


@app.get("/api/ask/config")
def ask_config() -> dict:
    return {"enabled": agent.configured and pool.configured, "model": agent.cfg["model"]}


@app.get("/api/briefing")
def get_briefing() -> dict:
    """The shift briefing card. Asking for it is what keeps it fresh (see agent.Briefing)."""
    return briefing.view(agent.configured and pool.configured)


@app.post("/api/briefing/refresh")
def refresh_briefing() -> dict:
    if not (agent.configured and pool.configured):
        raise HTTPException(503, "Ask needs Greenplum and a language model")
    briefing.refresh()
    return {"refreshing": True}


@app.post("/api/ask")
def ask(body: dict = Body(...)) -> dict:
    if not agent.configured:
        raise HTTPException(503, "no language model configured")
    q = str(body.get("question", "")).strip()
    if not q:
        raise HTTPException(400, "empty question")
    if not hublink.up:  # the record and the language model are both at the operations centre
        raise HTTPException(503, "Ask runs at the operations centre, and this site's link to it is down. "
                                 "Live alarms here are unaffected.")
    try:
        return agent.ask(q, body.get("history") or [], int(body.get("tz_offset_min", 0)), cams.cams)
    except OSError as e:  # model endpoint down or slow
        log.warning("ask failed: %s", e)
        raise HTTPException(502, "the language model did not answer")


def _zone_call(fn, *a):
    _gp()
    try:
        return fn(*a)
    except Invalid as e:
        raise HTTPException(400, str(e))
    except KeyError:
        raise HTTPException(404, "not found")


@app.get("/api/zones")
def zones_all() -> dict:
    _gp()
    applied = {c["cam"]: c.get("zones_version") for c in cams.cams}
    return {"version": zone_store.version(), "applied": applied, "zones": zone_store.zones(),
            "policies": zone_store.policies(), "audit": zone_store.audit(25)}


@app.post("/api/zones/{cam_id}")
def zone_create(cam_id: str, body: dict = Body(...)) -> dict:
    if cam_id not in {c["cam"] for c in cams.cams}:
        raise HTTPException(404, "unknown camera")
    return _zone_call(zone_store.save_zone, body, ACTOR, cam_id)


@app.put("/api/zones/{cam_id}/{zone_id}")
def zone_update(cam_id: str, zone_id: str, body: dict = Body(...)) -> dict:
    return _zone_call(zone_store.save_zone, body, ACTOR, cam_id, zone_id)


@app.delete("/api/zones/{cam_id}/{zone_id}")
def zone_retire(cam_id: str, zone_id: str) -> dict:
    _zone_call(zone_store.retire_zone, cam_id, zone_id, ACTOR)
    return {"retired": f"{cam_id}/{zone_id}"}


@app.post("/api/policies")
def policy_create(body: dict = Body(...)) -> dict:
    return _zone_call(zone_store.save_policy, body, ACTOR)


@app.put("/api/policies/{policy_id}")
def policy_update(policy_id: str, body: dict = Body(...)) -> dict:
    return _zone_call(zone_store.save_policy, body, ACTOR, policy_id)


@app.post("/api/policies/{policy_id}/apply")
def policy_apply(policy_id: str, body: dict = Body(...)) -> dict:
    n = _zone_call(zone_store.apply_policy, policy_id, list(body.get("cam_ids") or []), ACTOR)
    return {"zones_changed": n}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(UI / "index.html", headers={"Cache-Control": "no-store"})


class UIFiles(StaticFiles):
    """The UI, with browsers told to recheck every load (ETag makes that cheap): a page left open across
    an update otherwise keeps running old code, as on 2026-10-23 when a stale wall froze its 7th camera."""

    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/", UIFiles(directory=UI), name="ui")
