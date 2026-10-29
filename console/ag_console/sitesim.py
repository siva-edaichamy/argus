"""Simulated sites for the fleet view: heartbeats only, every one marked `kind: simulated`.

    python -m ag_console.sitesim [--sites 8]

The demo has two real sites (site/run_site.py) running the full alarm path. These fill out the operations
centre's fleet so rings, rollouts and link outages can be shown at a realistic scale. They raise no alarms
and send no events: nothing they do reaches the alarm record or the metrics, so no figure is made up from them.

Each one, from a fixed seed: a camera count, a link that drops now and then for a few minutes (its backlog grows,
then drains when the link returns, as a real uplink's would), and a release it adopts some minutes after the
hub sets one for its ring (published on ag.fleet).
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import time
from datetime import UTC, datetime
from pathlib import Path

import pika
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from .feeds import rabbit_uri  # noqa: E402
from .uplink import FLEET, HUB_EXCHANGE, declare_hub  # noqa: E402

log = logging.getLogger("sitesim")
REGIONS = ["East", "East", "Central", "Central", "West", "West", "South", "North"]
BEAT_S = 5.0


class Site:
    def __init__(self, n: int, rng: random.Random):
        self.id = f"sim{n:02d}"
        self.name = f"Facility {n:02d} (simulated)"
        self.region = REGIONS[(n - 1) % len(REGIONS)]
        self.rng = random.Random(rng.random())
        self.cams = self.rng.choice([4, 6, 8, 8, 12, 16])
        self.version = "v0-sim"
        self.desired: str | None = None
        self.adopt_at: float | None = None
        self.down_until = 0.0
        self.backlog = 0
        self.dead_cam_until = 0.0

    def step(self, now: float) -> dict | None:
        """One heartbeat, or None while the simulated link is down (a site out of contact sends nothing)."""
        if now < self.down_until:
            self.backlog += self.rng.randint(0, 6)  # events keep being recorded at the site
            return None
        if self.rng.random() < 0.0015:  # about one outage per hour per site, 1-6 minutes
            self.down_until = now + self.rng.uniform(60, 360)
            log.info("%s: link down for %.0f s", self.id, self.down_until - now)
            return None
        self.backlog = max(0, self.backlog - self.rng.randint(40, 120))
        if self.rng.random() < 0.001:
            self.dead_cam_until = now + self.rng.uniform(120, 900)
        if self.adopt_at and now >= self.adopt_at:
            log.info("%s: now running %s", self.id, self.desired)
            self.version, self.adopt_at = self.desired, None
        live = self.cams - (1 if now < self.dead_cam_until else 0)
        return {"site_id": self.id, "name": self.name, "kind": "simulated", "region": self.region,
                "sent_at": datetime.now(UTC).isoformat(), "link": "up", "version": self.version,
                "backlog": self.backlog, "cameras": {"total": self.cams, "live": live},
                "desired": {"desired_version": self.desired}}

    def fleet(self, doc: dict, now: float) -> None:
        mine = doc.get("sites", {}).get(self.id) or {}
        want = mine.get("desired_version")
        if want and want != self.version and want != self.desired:
            self.desired = want
            self.adopt_at = now + self.rng.uniform(20, 180)  # pull, verify, restart: minutes, not instant
        elif not want:
            self.desired, self.adopt_at = None, None


def run(n: int, seed: int) -> None:
    uri = rabbit_uri()
    if not uri:
        raise SystemExit("no RabbitMQ: set AG_RABBIT_URI or bind a p.rabbitmq service")
    rng = random.Random(seed)
    sites = [Site(i + 1, rng) for i in range(n)]
    while True:
        try:
            conn = pika.BlockingConnection(pika.URLParameters(uri))
            ch = conn.channel()
            declare_hub(ch)

            def on_fleet(c, m, _p, body: bytes) -> None:
                c.basic_ack(m.delivery_tag)
                try:
                    doc = json.loads(body)
                except ValueError:
                    return
                for s in sites:
                    s.fleet(doc, time.time())

            ch.basic_qos(prefetch_count=10)
            ch.basic_consume(FLEET, on_fleet, arguments={"x-stream-offset": "last"})
            log.info("%d simulated sites", n)
            while True:
                now = time.time()
                for s in sites:
                    if (hb := s.step(now)) is not None:
                        ch.basic_publish(HUB_EXCHANGE, f"{s.id}.heartbeat", json.dumps(hb).encode(),
                                         pika.BasicProperties(content_type="application/json", delivery_mode=2,
                                                              headers={"site_id": s.id, "kind": "heartbeat"}))
                conn.process_data_events(time_limit=BEAT_S)
        except Exception as e:
            log.warning("sitesim: %s; reconnecting", e)
            time.sleep(5)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sites", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    run(a.sites, a.seed)
