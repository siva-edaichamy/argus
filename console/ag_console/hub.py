"""ag-hub: the operations centre. Every site at once: fleet, alarms, metrics, and fleet management.

    uv run uvicorn ag_console.hub:app --port 8099

It reads only what ag-hub-ingest has written to Greenplum, so it never reaches into a site: a site with its link
down shows as it was when last heard, and says so. Management changes (a site's ring and bandwidth cap, the
release each ring should run) are recorded in ag_silver.fleet_audit and published on `ag.fleet`, where each
site's ag-uplink picks them up when its link allows.

Live sites send a heartbeat every 5 s; one not heard for LINK_DOWN_S is shown as out of contact. Times here are
the real clock (now()), not ref_ts(): the fleet is live, while ref_ts() exists for replayed footage.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pika
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from .db import pool  # noqa: E402
from .feeds import rabbit_uri  # noqa: E402
from .uplink import FLEET, declare_hub  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("hub")
UI = Path(__file__).resolve().parents[1] / "ui"
LINK_DOWN_S = 20
RINGS = ("canary", "early", "broad")
ACTOR = "operator@hub"  # no sign-in in the demo; the fleet audit records this
OPEN_WINDOW_H = 12  # an alarm left uncleared longer than this (a console restarted under it) is not "open"



def _rows(sql: str, **p) -> list[dict]:
    if not pool.configured:
        raise HTTPException(503, "Greenplum is not configured")
    return pool.rows(sql, **p)


def _iso(rows: list[dict]) -> list[dict]:
    for r in rows:
        for k, v in r.items():
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()
    return rows


# ---- fleet settings out to the sites

class FleetPublisher(threading.Thread):
    """Publishes the fleet settings on ag.fleet on every change and every 30 s, so a site whose link comes back
    (it reads from the stream's last chunk) has the current settings within seconds."""

    def __init__(self, uri: str):
        super().__init__(name="fleet", daemon=True)
        self.uri, self._kick = uri, threading.Event()

    def kick(self) -> None:
        self._kick.set()

    def run(self) -> None:
        while True:
            try:
                conn = pika.BlockingConnection(pika.URLParameters(self.uri))
                ch = conn.channel()
                declare_hub(ch)
                while True:
                    ch.basic_publish(FLEET, "", json.dumps(fleet_doc(), default=str).encode(),
                                     pika.BasicProperties(content_type="application/json", delivery_mode=2))
                    self._kick.wait(30)
                    self._kick.clear()
                    conn.process_data_events(0)
            except Exception as e:
                log.warning("fleet publisher: %s; retrying", e)
                threading.Event().wait(5)


def fleet_doc() -> dict:
    rings = {r["ring"]: r["desired_version"] for r in pool.rows("SELECT ring, desired_version FROM ag_silver.fleet_ring")}
    sites = {}
    for s in pool.rows("SELECT s.site_id, coalesce(c.ring, 'broad') AS ring, c.bandwidth_kbps "
                       "FROM ag_silver.site s LEFT JOIN ag_silver.site_config c USING (site_id)"):
        sites[s["site_id"]] = {"ring": s["ring"], "desired_version": rings.get(s["ring"]),
                               "bandwidth_kbps": s["bandwidth_kbps"]}
    return {"rings": rings, "sites": sites}


fleet_pub = FleetPublisher(rabbit_uri()) if rabbit_uri() else None


@asynccontextmanager
async def lifespan(_: FastAPI):
    if fleet_pub:
        fleet_pub.start()
    yield


app = FastAPI(title="ag-hub", lifespan=lifespan)


# ---- read side

@app.get("/api/hub/sites")
def sites() -> dict:
    rows = _iso(_rows(f"""
        WITH open_a AS (
            SELECT site_id, count(*) AS open_alarms, count(*) FILTER (WHERE state = 'NEW') AS unacked
            FROM ag_silver.alarm
            WHERE state <> 'CLEARED' AND raised_at >= now() - interval '{OPEN_WINDOW_H} hours' AND site_id IS NOT NULL
            GROUP BY 1),
        today AS (
            SELECT site_id, count(*) AS alarms_24h FROM ag_silver.alarm
            WHERE raised_at >= now() - interval '24 hours' AND site_id IS NOT NULL GROUP BY 1)
        SELECT s.site_id, s.name, s.kind, s.region, s.first_heard, s.last_heard, s.version, s.cameras_total,
               s.cameras_live, s.backlog, s.detail, coalesce(c.ring, 'broad') AS ring, c.bandwidth_kbps,
               r.desired_version, extract(epoch FROM now() - s.last_heard)::int AS age_s,
               coalesce(o.open_alarms, 0) AS open_alarms, coalesce(o.unacked, 0) AS unacked,
               coalesce(t.alarms_24h, 0) AS alarms_24h
        FROM ag_silver.site s
        LEFT JOIN ag_silver.site_config c USING (site_id)
        LEFT JOIN ag_silver.fleet_ring r ON r.ring = coalesce(c.ring, 'broad')
        LEFT JOIN open_a o USING (site_id)
        LEFT JOIN today t USING (site_id)
        ORDER BY s.kind, s.site_id"""))
    for r in rows:
        d = r.get("detail") or {}
        if r["age_s"] is not None and r["age_s"] > LINK_DOWN_S:
            r["link"] = "out of contact"
        else:
            r["link"] = d.get("link") or "up"
        r["current"] = not r["desired_version"] or r["version"] == r["desired_version"]
    return {"sites": rows, "link_down_s": LINK_DOWN_S}


@app.get("/api/hub/alarms")
def alarms(hours: int = 24) -> dict:
    h = max(1, min(int(hours), 24 * 7))
    rows = _iso(_rows(f"""
        WITH tri AS (
            SELECT DISTINCT ON (alarm_id) alarm_id, detail->'triage'->>'priority' AS priority
            FROM ag_silver.alarm_audit WHERE action = 'triaged' AND at >= now() - interval '{h + 1} hours'
            ORDER BY alarm_id, at DESC)
        SELECT a.alarm_id, a.site_id, coalesce(s.name, a.site_id) AS site_name, s.kind, a.cam_id, a.cam_name,
               a.zones, a.state, a.raised_at, a.acked_at, a.cleared_at, a.incident_id, t.priority,
               a.state <> 'CLEARED' AND a.raised_at >= now() - interval '{OPEN_WINDOW_H} hours' AS open
        FROM ag_silver.alarm a
        LEFT JOIN ag_silver.site s USING (site_id)
        LEFT JOIN tri t USING (alarm_id)
        WHERE a.raised_at >= now() - interval '{h} hours' AND a.site_id IS NOT NULL
        ORDER BY a.raised_at DESC
        LIMIT 300"""))
    return {"alarms": rows, "hours": h}


@app.get("/api/hub/metrics")
def metrics(hours: int = 24) -> dict:
    h = max(1, min(int(hours), 24 * 7))
    per_hour = _iso(_rows(f"""
        SELECT site_id, date_trunc('hour', raised_at) AS hour, count(*) AS alarms
        FROM ag_silver.alarm WHERE raised_at >= now() - interval '{h} hours' AND site_id IS NOT NULL
        GROUP BY 1, 2 ORDER BY 2"""))
    response = _rows(f"""
        SELECT site_id, count(*) AS alarms, count(acked_at) AS acked,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM acked_at - raised_at))
                   FILTER (WHERE acked_at IS NOT NULL) AS ack_median_s,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM cleared_at - raised_at))
                   FILTER (WHERE cleared_at IS NOT NULL AND r.alarm_id IS NULL) AS clear_median_s
        FROM ag_silver.alarm
        LEFT JOIN (SELECT DISTINCT alarm_id FROM ag_silver.alarm_audit  -- a demo reset is not an officer's clear
                   WHERE action = 'cleared' AND actor = 'demo-reset') r USING (alarm_id)
        WHERE raised_at >= now() - interval '{h} hours' AND site_id IS NOT NULL
        GROUP BY 1""")
    triage = _rows(f"""
        WITH last AS (
            SELECT DISTINCT ON (alarm_id) alarm_id, site_id, detail->'triage'->>'priority' AS priority
            FROM ag_silver.alarm_audit
            WHERE action = 'triaged' AND at >= now() - interval '{h} hours' AND site_id IS NOT NULL
            ORDER BY alarm_id, at DESC)
        SELECT site_id, priority, count(*) AS n FROM last GROUP BY 1, 2""")
    # link uptime: the share of minutes, since the site was first heard inside the window, that carry a heartbeat
    uptime = _rows(f"""
        WITH m AS (
            SELECT site_id, count(DISTINCT date_trunc('minute', received_at)) AS heard
            FROM ag_bronze.site_heartbeat WHERE received_at >= now() - interval '{h} hours' GROUP BY 1)
        SELECT s.site_id, m.heard,
               greatest(1, ceil(extract(epoch FROM now() - greatest(s.first_heard, now() - interval '{h} hours')) / 60))::int
                   AS minutes
        FROM ag_silver.site s JOIN m USING (site_id)""")
    return {"hours": h, "per_hour": per_hour, "response": response, "triage": triage, "uptime": uptime}


@app.get("/api/hub/fleet")
def fleet() -> dict:
    rings = _iso(_rows("SELECT ring, position, desired_version, updated_at, updated_by FROM ag_silver.fleet_ring "
                       "ORDER BY position"))
    versions = [r["version"] for r in _rows("SELECT version, max(last_heard) AS seen FROM ag_silver.site "
                                            "WHERE version IS NOT NULL GROUP BY 1 ORDER BY 2 DESC")]
    audit = _iso(_rows("SELECT at, actor, action, target, detail FROM ag_silver.fleet_audit "
                       "ORDER BY at DESC LIMIT 40"))
    return {"rings": rings, "versions": versions, "audit": audit}


# ---- management: every change in one transaction with its audit row, then out to the sites

def _audit(c, action: str, target: str, detail: dict) -> None:
    c.run("INSERT INTO ag_silver.fleet_audit (audit_id, actor, action, target, detail) "
          "VALUES (:i, :a, :act, :t, CAST(:d AS jsonb))",
          i=uuid.uuid4().hex, a=ACTOR, act=action, t=target, d=json.dumps(detail))


def _changed() -> None:
    if fleet_pub:
        fleet_pub.kick()


@app.put("/api/hub/rings/{ring}")
def set_ring(ring: str, body: dict = Body(...)) -> dict:
    if ring not in RINGS:
        raise HTTPException(404, "unknown ring")
    v = (str(body.get("desired_version") or "").strip() or None)
    if v and len(v) > 64:
        raise HTTPException(400, "version too long")
    with pool.tx() as c:
        old = c.run("SELECT desired_version FROM ag_silver.fleet_ring WHERE ring = :r", r=ring)
        c.run("UPDATE ag_silver.fleet_ring SET desired_version = :v, updated_at = now(), updated_by = :a "
              "WHERE ring = :r", v=v, a=ACTOR, r=ring)
        _audit(c, "release", ring, {"from": old[0][0] if old else None, "to": v})
    _changed()
    return fleet()


@app.post("/api/hub/rings/{ring}/promote")
def promote(ring: str) -> dict:
    """The next ring takes this ring's release: canary -> early -> broad, one step at a time."""
    if ring not in RINGS[:-1]:
        raise HTTPException(400, "only canary and early promote")
    nxt = RINGS[RINGS.index(ring) + 1]
    v = _rows("SELECT desired_version FROM ag_silver.fleet_ring WHERE ring = :r", r=ring)
    if not v or not v[0]["desired_version"]:
        raise HTTPException(400, f"{ring} has no release to promote")
    return set_ring(nxt, {"desired_version": v[0]["desired_version"]})


@app.put("/api/hub/sites/{site_id}")
def set_site(site_id: str, body: dict = Body(...)) -> dict:
    if not _rows("SELECT 1 AS x FROM ag_silver.site WHERE site_id = :s", s=site_id):
        raise HTTPException(404, "unknown site")
    ring = body.get("ring") or "broad"
    if ring not in RINGS:
        raise HTTPException(400, "unknown ring")
    kbps = body.get("bandwidth_kbps")
    kbps = int(kbps) if kbps not in (None, "", 0, "0") else None
    if kbps is not None and not 8 <= kbps <= 10_000_000:
        raise HTTPException(400, "bandwidth_kbps: 8 to 10,000,000, or empty for no cap")
    with pool.tx() as c:
        c.run("INSERT INTO ag_silver.site_config (site_id, ring, bandwidth_kbps, updated_at, updated_by) "
              "VALUES (:s, :r, :k, now(), :a) ON CONFLICT (site_id) DO UPDATE SET ring = excluded.ring, "
              "bandwidth_kbps = excluded.bandwidth_kbps, updated_at = now(), updated_by = excluded.updated_by",
              s=site_id, r=ring, k=kbps, a=ACTOR)
        _audit(c, "settings", site_id, {"ring": ring, "bandwidth_kbps": kbps})
    _changed()
    return {"ok": True}


# ---- UI

@app.get("/")
def index() -> FileResponse:
    return FileResponse(UI / "hub" / "index.html", headers={"Cache-Control": "no-store"})


class UIFiles(StaticFiles):
    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/vendor", UIFiles(directory=UI / "vendor"), name="vendor")
app.mount("/", UIFiles(directory=UI / "hub"), name="ui")
