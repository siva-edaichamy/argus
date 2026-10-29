"""ag-hub-ingest: every site's events, from the hub's stream into Greenplum.

    python -m ag_console.hubingest

    ag.hub-events (header kind) -> zone      ag_bronze.zone_event
                                   track     ag_silver.track
                                   alarm     ag_silver.alarm + ag_silver.alarm_audit
                                   handoff   ag_silver.handoff
                                   heartbeat ag_silver.site (upsert) + ag_bronze.site_heartbeat (append)

The same writers as devsink (each row carries its site_id), fed from one stream that ag-uplink fills at each
site. The offset reached is stored in ag_silver.ingest_offset after the rows it covers, so a restart resumes
there; ids written in the last few minutes are loaded at start, so a repeat (a site's uplink restarting
between the hub's confirm and its own save) is dropped, not doubled.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

import pika
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from .db import pool  # noqa: E402  (needs the env first)
from .devsink import FLUSH_ROWS, FLUSH_S, AlarmEvents, Handoffs, Tracks, ZoneEvents, _values  # noqa: E402
from .feeds import rabbit_uri  # noqa: E402
from .uplink import HUB_STREAM, declare_hub  # noqa: E402

log = logging.getLogger("hubingest")


class Heartbeats:
    def __init__(self):
        self.buf: list[dict] = []
        self.written = 0

    def add(self, hb: dict) -> None:
        self.buf.append(hb)

    def flush(self) -> None:
        rows = [{"site_id": h["site_id"], "sent_at": h["sent_at"], "payload": json.dumps(h)} for h in self.buf]
        vals, params = _values(rows, ["site_id", "sent_at", "payload"], {"sent_at": "timestamptz", "payload": "jsonb"})
        latest = {h["site_id"]: h for h in self.buf}  # one upsert per site per flush
        site_cols = ["site_id", "name", "kind", "region", "last_heard", "version", "cameras_total", "cameras_live",
                     "backlog", "detail"]
        site_rows = [{"site_id": s, "name": h.get("name") or s, "kind": h.get("kind") or "real",
                      "region": h.get("region"), "last_heard": h["sent_at"], "version": h.get("version"),
                      "cameras_total": (h.get("cameras") or {}).get("total"),
                      "cameras_live": (h.get("cameras") or {}).get("live"), "backlog": h.get("backlog"),
                      "detail": json.dumps({k: h.get(k) for k in ("link", "down_for_s", "backlog_by_stream", "sent",
                                                                  "sent_bytes", "desired", "console_url")})}
                     for s, h in latest.items()]
        svals, sparams = _values(site_rows, site_cols, {"last_heard": "timestamptz", "cameras_total": "int",
                                                        "cameras_live": "int", "backlog": "int", "detail": "jsonb"})
        upd = ", ".join(f"{c} = excluded.{c}" for c in site_cols[1:])
        with pool.tx() as c:
            c.run(f"INSERT INTO ag_bronze.site_heartbeat (site_id, sent_at, payload) VALUES {vals}", **params)
            c.run(f"INSERT INTO ag_silver.site ({', '.join(site_cols)}) VALUES {svals} "
                  f"ON CONFLICT (site_id) DO UPDATE SET {upd}", **sparams)


def _stored_offset():
    r = pool.rows('SELECT "offset" FROM ag_silver.ingest_offset WHERE stream = :s', s=HUB_STREAM)
    return r[0]["offset"] + 1 if r else "first"


def _save_offset(off: int) -> None:
    with pool.conn() as c:
        c.run('INSERT INTO ag_silver.ingest_offset (stream, "offset", updated_at) VALUES (:s, :o, now()) '
              'ON CONFLICT (stream) DO UPDATE SET "offset" = excluded."offset", updated_at = now()',
              s=HUB_STREAM, o=off)


def run() -> None:
    uri = rabbit_uri()
    if not uri:
        raise SystemExit("no RabbitMQ: set AG_RABBIT_URI or bind a p.rabbitmq service")
    targets = {"zone": ZoneEvents(), "track": Tracks(), "alarm": AlarmEvents(), "handoff": Handoffs(),
               "heartbeat": Heartbeats()}
    while True:
        try:
            for t in targets.values():
                if hasattr(t, "offset"):
                    t.offset()  # loads the ids written lately, for the repeat check
            conn = pika.BlockingConnection(pika.URLParameters(uri))
            ch = conn.channel()
            declare_hub(ch)
            ch.basic_qos(prefetch_count=FLUSH_ROWS)
            start = _stored_offset()
            log.info("%s from %s", HUB_STREAM, start)
            state = {"tags": [], "off": None, "n": 0}

            def on(_c, m, p, body: bytes) -> None:
                h = p.headers or {}
                t = targets.get(h.get("kind"))
                if t is not None:
                    try:
                        rec = json.loads(body)
                        rec.setdefault("site_id", h.get("site_id"))
                        t.add(rec)
                    except (KeyError, ValueError) as e:
                        log.warning("%s: bad message: %s", h.get("kind"), e)
                state["tags"].append(m.delivery_tag)
                state["off"] = h.get("x-stream-offset", state["off"])
                state["n"] += 1

            ch.basic_consume(HUB_STREAM, on, arguments={"x-stream-offset": start})
            last = time.monotonic()
            while True:
                conn.process_data_events(time_limit=0.5)
                if state["n"] >= FLUSH_ROWS or (state["tags"] and time.monotonic() - last >= FLUSH_S):
                    for t in targets.values():
                        if t.buf or getattr(t, "audit", None):
                            n = len(t.buf)
                            t.flush()
                            t.written += n
                            t.buf = []
                    if state["off"] is not None:
                        _save_offset(state["off"])  # after the rows: a crash in between repeats, never skips
                    for tag in state["tags"]:
                        ch.basic_ack(tag)
                    state.update(tags=[], n=0)
                    last = time.monotonic()
                elif not state["tags"]:
                    last = time.monotonic()
        except Exception as e:
            log.warning("hub ingest: %s; restarting in 5 s", e, exc_info=True)
            for t in targets.values():
                t.buf = []
                if isinstance(t, AlarmEvents):
                    t.audit = []
            threading.Event().wait(5)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    run()
