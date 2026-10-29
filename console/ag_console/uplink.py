"""ag-uplink: one site's events to the hub, store-and-forward across a denied, disrupted or limited link.

    python -m ag_console.uplink        # per site; site/run_site.py starts it with the site's settings

The site's RabbitMQ keeps its streams for days, so the site never needs the hub to raise or handle an alarm.
This process reads those streams from where it last got to and republishes them to the hub's `ag.hub`
exchange, alarms first, then handoffs, zone events and tracks. A message is acknowledged locally only after
the hub has confirmed it, and the offset reached is saved on disk, so an outage or a restart resumes exactly
there: nothing is lost, and the hub drops the rare repeat by id.

The hub's fleet settings for this site (ring, release, bandwidth cap) come back over the same broker on
`ag.fleet`, so the site pulls them when its link allows and nothing is ever pushed into the site.

Env: AG_SITE_ID, AG_SITE_NAME, AG_RABBIT_URI (the site's broker), AG_HUB_RABBIT_URI (the hub's),
AG_VISION_URL (cameras live), AG_VERSION, AG_UPLINK_PORT (status and the demo's link switch, 127.0.0.1).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from collections import deque
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pika
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from .feeds import declare  # noqa: E402

log = logging.getLogger("uplink")
SITE_ID = os.environ.get("AG_SITE_ID", "")
SITE_NAME = os.environ.get("AG_SITE_NAME", SITE_ID)
SITE_REGION = os.environ.get("AG_SITE_REGION")
CONSOLE_URL = os.environ.get("AG_SITE_CONSOLE_URL")  # shown at the hub as a link to this site's own console
STREAMS = [("ag.alarm-events", "alarm"), ("ag.handoffs", "handoff"),  # priority order
           ("ag.zone-events", "zone"), ("ag.tracks", "track")]
HUB_EXCHANGE, HUB_STREAM, FLEET = "ag.hub", "ag.hub-events", "ag.fleet"
# The hub's stream holds every site's events until ag-hub-ingest has them in Greenplum; capped by size from
# the start (the broker blocked publishers once when 7 days of events outgrew its disk, 2026-10-29).
HUB_ARGS = {"x-queue-type": "stream", "x-max-age": "14D", "x-max-length-bytes": 4 * 1024**3,
            "x-stream-max-segment-size-bytes": 100 * 1024**2}
FLEET_ARGS = {"x-queue-type": "stream", "x-max-age": "2D", "x-max-length-bytes": 64 * 1024**2}
HEARTBEAT_S, BATCH, PREFETCH = 5.0, 200, 500
STATE_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "argus" / "site" / (SITE_ID or "site")


def declare_hub(ch) -> None:
    """The hub's side: idempotent, so whichever site connects first creates it."""
    ch.exchange_declare(HUB_EXCHANGE, "topic", durable=True)
    ch.queue_declare(HUB_STREAM, durable=True, arguments=HUB_ARGS)
    ch.queue_bind(HUB_STREAM, HUB_EXCHANGE, "#")
    ch.exchange_declare(FLEET, "fanout", durable=True)
    ch.queue_declare(FLEET, durable=True, arguments=FLEET_ARGS)
    ch.queue_bind(FLEET, FLEET, "")


class Uplink:
    def __init__(self):
        self.local_uri = os.environ["AG_RABBIT_URI"]
        self.hub_uri = os.environ.get("AG_HUB_RABBIT_URI", "")
        self.vision = os.environ.get("AG_VISION_URL", "").split(",")[0].strip().rstrip("/")
        self.version = os.environ.get("AG_VERSION", "dev")
        self.link_wanted = True             # the demo's switch: False simulates the WAN going down
        self.hub_ok = False
        self.down_since: float | None = None
        self.buf: dict[str, deque] = {k: deque() for _, k in STREAMS}
        self.latest: dict[str, int] = {}    # newest offset seen in each local stream
        self.done: dict[str, int] = self._load()  # newest offset the hub has confirmed
        self.sent = {k: 0 for _, k in STREAMS}
        self.sent_bytes = 0
        self.desired: dict = {}             # this site's entry from the hub's fleet settings
        self.rings: dict = {}
        self._tokens, self._tick = 0.0, time.monotonic()
        self._lock = threading.Lock()
        self.cams = {"total": 0, "live": 0}

    # ---- offsets on disk: the only state; everything else is in the brokers
    def _path(self) -> Path:
        return STATE_DIR / "uplink-offsets.json"

    def _load(self) -> dict[str, int]:
        try:
            return {k: int(v) for k, v in json.loads(self._path().read_text()).items()}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self._path().with_suffix(".tmp")
        tmp.write_text(json.dumps(self.done))
        tmp.replace(self._path())

    # ---- what the site console and the hub see
    def backlog(self) -> dict[str, int]:
        return {k: max(0, self.latest.get(k, -1) - self.done.get(k, -1)) for _, k in STREAMS}

    def link(self) -> str:
        if not self.link_wanted:
            return "down"
        return "up" if self.hub_ok else "unreachable"

    def status(self) -> dict:
        b = self.backlog()
        return {"site_id": SITE_ID, "name": SITE_NAME, "link": self.link(), "simulated_outage": not self.link_wanted,
                "down_for_s": round(time.monotonic() - self.down_since) if self.down_since else 0,
                "backlog": sum(b.values()), "backlog_by_stream": b, "sent": dict(self.sent),
                "sent_bytes": self.sent_bytes, "version": self.version, "desired": self.desired,
                "cameras": self.cams}

    def set_link(self, up: bool) -> None:
        with self._lock:
            if up != self.link_wanted:
                log.warning("demo: WAN link %s", "restored" if up else "cut")
            self.link_wanted = up

    # ---- the loop
    def run(self) -> None:
        threading.Thread(target=self._cameras, name="cameras", daemon=True).start()
        while True:
            try:
                self._run_local()
            except Exception as e:
                log.warning("site broker: %s; reconnecting", e)
                for d in self.buf.values():
                    d.clear()  # unacknowledged: the broker redelivers them from the saved offset
                time.sleep(3)

    def _run_local(self) -> None:
        conn = pika.BlockingConnection(pika.URLParameters(self.local_uri))
        ch = conn.channel()
        declare(ch)
        ch.basic_qos(prefetch_count=PREFETCH)
        tail = conn.channel()
        tail.basic_qos(prefetch_count=PREFETCH)
        for q, kind in STREAMS:
            start = self.done[kind] + 1 if kind in self.done else "first"
            ch.basic_consume(q, self._on(kind), arguments={"x-stream-offset": start})
            tail.basic_consume(q, self._on_tail(kind), arguments={"x-stream-offset": "last"})
            log.info("%s from %s", q, start)
        hub = None
        last_beat = last_save = 0.0
        while True:
            conn.process_data_events(time_limit=0.2)
            if self.link_wanted:
                if hub is None:
                    hub = self._connect_hub()
                if hub is not None:
                    try:
                        self._forward(hub, ch)
                        hub[0].process_data_events(0)
                        if time.monotonic() - last_beat >= HEARTBEAT_S:
                            self._heartbeat(hub)
                            last_beat = time.monotonic()
                    except Exception as e:
                        log.warning("hub: %s", e)
                        hub = self._drop(hub)
            elif hub is not None:
                hub = self._drop(hub)  # the demo cut the link: close it as a real outage would
            if self.link() == "up":
                self.down_since = None
            elif self.down_since is None:
                self.down_since = time.monotonic()
            if time.monotonic() - last_save >= 1.0:
                self._save()
                last_save = time.monotonic()

    def _on(self, kind: str):
        def on(_c, m, p, body: bytes) -> None:
            off = (p.headers or {}).get("x-stream-offset")
            self.buf[kind].append((off, m.delivery_tag, m.routing_key, body))
        return on

    def _on_tail(self, kind: str):
        def on(c, m, p, _body: bytes) -> None:
            off = (p.headers or {}).get("x-stream-offset")
            if off is not None and off > self.latest.get(kind, -1):
                self.latest[kind] = off
            c.basic_ack(m.delivery_tag)
        return on

    def _connect_hub(self):
        if not self.hub_uri:
            return None
        try:
            hconn = pika.BlockingConnection(pika.URLParameters(self.hub_uri))
            hch = hconn.channel()
            declare_hub(hch)
            hch.confirm_delivery()
            fch = hconn.channel()
            fch.basic_qos(prefetch_count=10)
            fch.basic_consume(FLEET, self._on_fleet, arguments={"x-stream-offset": "last"})
            self.hub_ok = True
            log.info("hub connected")
            return hconn, hch
        except Exception as e:
            if self.hub_ok or self.down_since is None:
                log.warning("hub unreachable: %s", e)
            self.hub_ok = False
            return None

    def _drop(self, hub) -> None:
        self.hub_ok = False
        try:
            hub[0].close()
        except Exception:
            pass
        return None

    def _bucket(self, n: int) -> bool:
        """Bandwidth cap from the hub (bandwidth_kbps); None = no cap."""
        kbps = self.desired.get("bandwidth_kbps")
        if not kbps:
            return True
        now = time.monotonic()
        rate = kbps * 1000 / 8
        self._tokens = min(rate, self._tokens + (now - self._tick) * rate)
        self._tick = now
        if self._tokens < n:
            return False
        self._tokens -= n
        return True

    def _forward(self, hub, local_ch) -> None:
        _, hch = hub
        budget = BATCH
        for _, kind in STREAMS:  # priority: an alarm never waits behind a backlog of tracks
            d = self.buf[kind]
            while d and budget:
                off, tag, rk, body = d[0]
                if not self._bucket(len(body)):
                    return
                hch.basic_publish(HUB_EXCHANGE, f"{SITE_ID}.{kind}.{rk}", body, pika.BasicProperties(
                    content_type="application/json", delivery_mode=2,
                    headers={"site_id": SITE_ID, "kind": kind}))  # confirmed: raises if the hub refuses
                d.popleft()
                local_ch.basic_ack(tag)
                if off is not None:
                    self.done[kind] = off
                self.sent[kind] += 1
                self.sent_bytes += len(body)
                budget -= 1

    def _heartbeat(self, hub) -> None:
        _, hch = hub
        body = {"site_id": SITE_ID, "name": SITE_NAME, "kind": "real", "region": SITE_REGION,
                "console_url": CONSOLE_URL, "sent_at": datetime.now(UTC).isoformat(),
                **{k: v for k, v in self.status().items() if k not in ("site_id", "name")}}
        hch.basic_publish(HUB_EXCHANGE, f"{SITE_ID}.heartbeat", json.dumps(body).encode(), pika.BasicProperties(
            content_type="application/json", delivery_mode=2, headers={"site_id": SITE_ID, "kind": "heartbeat"}))

    def _on_fleet(self, c, m, _p, body: bytes) -> None:
        c.basic_ack(m.delivery_tag)
        try:
            fleet = json.loads(body)
        except ValueError:
            return
        mine = fleet.get("sites", {}).get(SITE_ID, {})
        if mine != self.desired:
            log.info("fleet settings from the hub: %s", mine)
        self.desired, self.rings = mine, fleet.get("rings", {})

    def _cameras(self) -> None:
        while True:
            try:
                with urllib.request.urlopen(self.vision + "/cams", timeout=3) as r:
                    cams = json.load(r)
                self.cams = {"total": len(cams), "live": sum(c.get("state") == "live" for c in cams)}
            except Exception:
                self.cams = {"total": self.cams["total"], "live": 0}
            time.sleep(5)


def serve(up: Uplink, port: int) -> None:
    class H(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._send(200, up.status()) if self.path == "/status" else self._send(404, {})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/link":
                return self._send(404, {})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                up.set_link(bool(json.loads(self.rfile.read(n) or b"{}").get("up")))
            except ValueError:
                return self._send(400, {"error": "body: {\"up\": true|false}"})
            self._send(200, up.status())

        def log_message(self, *_a) -> None:
            pass

    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    if not SITE_ID:
        raise SystemExit("AG_SITE_ID is not set")
    up = Uplink()
    threading.Thread(target=serve, args=(up, int(os.environ.get("AG_UPLINK_PORT", "8097"))), name="http",
                     daemon=True).start()
    up.run()


if __name__ == "__main__":
    main()
