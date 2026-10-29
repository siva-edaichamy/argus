"""Dev stand-in for the SCDF jdbc-sinks: RabbitMQ streams -> Greenplum.

    python -m ag_console.devsink

    ag.zone-events  -> ag_bronze.zone_event   (append; crop images are not stored)
    ag.tracks       -> ag_silver.track        (upsert by track_id)
    ag.alarm-events -> ag_silver.alarm        (upsert by alarm_id) + ag_silver.alarm_audit (append)
    ag.handoffs     -> ag_silver.handoff      (insert once per handoff_id; no fingerprints exist on this stream)

Used while the foundation's SCDF server is unreachable from the workstation; `stream/argus.stream`
holds the SCDF definitions that replace it. Resumes from what Greenplum already holds (stream offset =
newest row minus a margin, then skips ids it has already written), so restarts don't double-count.
Batches rows: one multi-row INSERT per stream per flush (Greenplum hates row-at-a-time inserts).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import timedelta
from pathlib import Path

import pika
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from .db import pool  # noqa: E402  (needs the env first)
from .feeds import declare, rabbit_uri  # noqa: E402

log = logging.getLogger("devsink")
FLUSH_S, FLUSH_ROWS, MARGIN = 2.0, 300, timedelta(minutes=3)


def _values(rows: list[dict], cols: list[str], casts: dict[str, str]) -> tuple[str, dict]:
    parts, params = [], {}
    for i, r in enumerate(rows):
        ph = []
        for c in cols:
            params[f"{c}_{i}"] = r.get(c)
            ph.append(f":{c}_{i}" + (f"::{casts[c]}" if c in casts else ""))
        parts.append("(" + ", ".join(ph) + ")")
    return ", ".join(parts), params


class Target:
    """One stream -> one write. `resume_sql` returns (newest_ts, ids already written since newest-MARGIN)."""

    def __init__(self, queue: str, newest_sql: str, ids_sql: str | None):
        self.queue, self.newest_sql, self.ids_sql = queue, newest_sql, ids_sql
        self.buf: list[dict] = []
        self.seen: set[str] = set()
        self.written = 0

    def offset(self):
        newest = pool.rows(self.newest_sql)[0]["ts"]
        if newest is None:
            return "first"
        start = newest - MARGIN
        if self.ids_sql:
            self.seen = {r["id"] for r in pool.rows(self.ids_sql, since=start)}
        return start


class ZoneEvents(Target):
    def __init__(self):
        super().__init__("ag.zone-events",
                         "SELECT max((payload->>'published_at')::timestamptz) AS ts FROM ag_bronze.zone_event",
                         "SELECT event_id AS id FROM ag_bronze.zone_event "
                         "WHERE (payload->>'published_at')::timestamptz >= :since")

    def add(self, ev: dict) -> None:
        if ev["event_id"] in self.seen:
            return
        self.seen.add(ev["event_id"])
        ev.pop("crop_jpeg_b64", None)  # images stay out of the warehouse
        self.buf.append({"event_id": ev["event_id"], "cam_id": ev["cam_id"], "track_id": ev["track_id"],
                         "event_type": ev["event_type"], "zone_id": ev.get("zone_id"),
                         "observed_at": ev["observed_at"], "box_h_px": ev.get("box_h_px"),
                         "score": ev.get("score"), "payload": json.dumps(ev), "site_id": ev.get("site_id")})

    def flush(self) -> None:
        cols = ["event_id", "cam_id", "track_id", "event_type", "zone_id", "observed_at", "box_h_px", "score", "payload",
                "site_id"]
        vals, params = _values(self.buf, cols, {"observed_at": "timestamptz", "box_h_px": "real", "score": "real",
                                                "payload": "jsonb"})
        with pool.conn() as c:
            c.run(f"INSERT INTO ag_bronze.zone_event ({', '.join(cols)}) VALUES {vals}", **params)


class Tracks(Target):
    def __init__(self):
        super().__init__("ag.tracks", "SELECT max(last_seen) AS ts FROM ag_silver.track", None)  # upsert: no dedupe

    def add(self, t: dict) -> None:
        self.buf.append({k: t.get(k) for k in ("track_id", "cam_id", "cam_name", "mode", "first_seen", "last_seen",
                                               "max_box_h_px", "hits", "site_id")} | {"zones": t.get("zones") or []})

    def flush(self) -> None:
        rows = list({r["track_id"]: r for r in self.buf}.values())  # one row per key per statement
        cols = ["track_id", "cam_id", "cam_name", "mode", "first_seen", "last_seen", "max_box_h_px", "hits", "zones",
                "site_id"]
        vals, params = _values(rows, cols, {"first_seen": "timestamptz", "last_seen": "timestamptz",
                                            "max_box_h_px": "real", "hits": "int", "zones": "text[]"})
        with pool.conn() as c:
            c.run(f"INSERT INTO ag_silver.track ({', '.join(cols)}) VALUES {vals} "
                  "ON CONFLICT (track_id) DO UPDATE SET last_seen = excluded.last_seen, hits = excluded.hits, "
                  "max_box_h_px = excluded.max_box_h_px, zones = excluded.zones", **params)


class Handoffs(Target):
    COLS = ["handoff_id", "from_track", "from_cam", "to_track", "to_cam", "left_at", "arrived_at", "walk_s",
            "similarity", "runner_up", "candidates", "linked_at", "site_id"]

    def __init__(self):
        super().__init__("ag.handoffs", "SELECT max(linked_at) AS ts FROM ag_silver.handoff",
                         "SELECT handoff_id AS id FROM ag_silver.handoff WHERE linked_at >= :since")

    def add(self, h: dict) -> None:
        if h["handoff_id"] in self.seen:
            return
        self.seen.add(h["handoff_id"])
        self.buf.append({c: h.get(c) for c in self.COLS})

    def flush(self) -> None:
        ts = {c: "timestamptz" for c in ("left_at", "arrived_at", "linked_at")}
        vals, params = _values(self.buf, self.COLS, ts | {"walk_s": "real", "similarity": "real",
                                                          "runner_up": "real", "candidates": "int"})
        with pool.conn() as c:
            c.run(f"INSERT INTO ag_silver.handoff ({', '.join(self.COLS)}) VALUES {vals} "
                  "ON CONFLICT (handoff_id) DO NOTHING", **params)


class AlarmEvents(Target):
    def __init__(self):
        super().__init__("ag.alarm-events", "SELECT max(at) AS ts FROM ag_silver.alarm_audit",
                         "SELECT audit_id AS id FROM ag_silver.alarm_audit WHERE at >= :since")
        self.audit: list[dict] = []

    def add(self, rec: dict) -> None:
        if rec["audit_id"] in self.seen:
            return
        self.seen.add(rec["audit_id"])
        a = rec["alarm"]
        self.buf.append({"alarm_id": a["alarm_id"], "track_id": a.get("first_track") or "", "cam_id": a["cam_id"],
                         "cam_name": a.get("cam_name"), "zone_id": (a.get("zone_ids") or [None])[0],
                         "zones": a.get("zones") or [], "people": a.get("people"), "score": a.get("score"),
                         "state": a["state"], "raised_at": a["raised_at"], "published_at": a.get("published_at"),
                         "acked_at": a.get("acked_at"), "acked_by": a.get("acked_by"), "cleared_at": a.get("cleared_at"),
                         "incident_id": a.get("incident_id") or a["alarm_id"], "site_id": rec.get("site_id")})
        if rec["action"] != "updated":  # the audit trail records decisions, not head-count changes
            self.audit.append({"audit_id": rec["audit_id"], "alarm_id": a["alarm_id"], "action": rec["action"],
                               "actor": rec["actor"], "at": rec["at"], "detail": json.dumps(a),
                               "site_id": rec.get("site_id")})

    def flush(self) -> None:
        if self.buf:
            rows = list({r["alarm_id"]: r for r in self.buf}.values())
            cols = ["alarm_id", "track_id", "cam_id", "cam_name", "zone_id", "zones", "people", "score", "state",
                    "raised_at", "published_at", "acked_at", "acked_by", "cleared_at", "incident_id", "site_id"]
            ts = {c: "timestamptz" for c in ("raised_at", "published_at", "acked_at", "cleared_at")}
            vals, params = _values(rows, cols, ts | {"zones": "text[]", "people": "int", "score": "real"})
            upd = ", ".join(f"{c} = excluded.{c}" for c in cols[3:])
            with pool.conn() as c:
                c.run(f"INSERT INTO ag_silver.alarm ({', '.join(cols)}) VALUES {vals} "
                      f"ON CONFLICT (alarm_id) DO UPDATE SET {upd}", **params)
        if self.audit:
            cols = ["audit_id", "alarm_id", "action", "actor", "at", "detail", "site_id"]
            vals, params = _values(self.audit, cols, {"at": "timestamptz", "detail": "jsonb"})
            with pool.conn() as c:
                c.run(f"INSERT INTO ag_silver.alarm_audit ({', '.join(cols)}) VALUES {vals}", **params)
            self.written += len(self.audit)
            self.audit = []


def run() -> None:
    uri = rabbit_uri()
    if not uri:
        raise SystemExit("no RabbitMQ: set AG_RABBIT_URI or bind a p.rabbitmq service")
    targets = [ZoneEvents(), Tracks(), AlarmEvents(), Handoffs()]
    while True:
        try:
            conn = pika.BlockingConnection(pika.URLParameters(uri))
            ch = conn.channel()
            declare(ch)
            ch.basic_qos(prefetch_count=FLUSH_ROWS)
            for t in targets:
                off = t.offset()
                log.info("%s from %s", t.queue, off)

                def on(c, m, _p, body: bytes, t=t) -> None:
                    try:
                        t.add(json.loads(body))
                    except (KeyError, ValueError) as e:
                        log.warning("%s: bad message: %s", t.queue, e)
                    t.pending_tags = getattr(t, "pending_tags", []) + [m.delivery_tag]

                ch.basic_consume(t.queue, on, arguments={"x-stream-offset": off})
            last = time.monotonic()
            while True:
                conn.process_data_events(time_limit=0.5)
                full = any(len(t.buf) >= FLUSH_ROWS for t in targets)
                if full or time.monotonic() - last >= FLUSH_S:
                    for t in targets:
                        if t.buf or getattr(t, "audit", None):
                            n = len(t.buf)
                            t.flush()
                            t.written += n
                            t.buf = []
                        for tag in getattr(t, "pending_tags", []):  # ack only after Greenplum has the rows
                            ch.basic_ack(tag)
                        t.pending_tags = []
                    last = time.monotonic()
        except Exception as e:  # broker or database hiccup: reconnect and resume from Greenplum's high-water mark
            log.warning("devsink: %s; restarting in 5 s", e)
            for t in targets:
                t.buf, t.pending_tags = [], []
                if isinstance(t, AlarmEvents):
                    t.audit = []
            threading.Event().wait(5)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    run()
