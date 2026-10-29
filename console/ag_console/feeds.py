"""Background inputs: zone events from the RabbitMQ stream, camera status from ag-vision."""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import socket
import threading
import time
import urllib.parse
import urllib.request

import pika

from .alarms import AlarmBook

log = logging.getLogger(__name__)
EXCHANGE = "ag.events"
SITE_ID = os.environ.get("AG_SITE_ID", "")  # empty: a single deployment with no hub
STREAM_ARGS = {"x-queue-type": "stream", "x-max-age": "7D"}  # must match ag-vision's declarations
REID_ARGS = {"x-message-ttl": 120_000, "x-max-length": 2_000}  # must match ag_vision.bus


def declare(ch) -> None:
    """Every stream the console touches. Idempotent; arguments match ag_vision.bus."""
    ch.exchange_declare(EXCHANGE, "topic", durable=True)
    for q, key in (("ag.zone-events", "zone.#"), ("ag.tracks", "track.#"), ("ag.alarm-events", "alarm.#"),
                     ("ag.config", "config.#"), ("ag.handoffs", "handoff.#")):
        ch.queue_declare(q, durable=True, arguments=STREAM_ARGS)
        ch.queue_bind(q, EXCHANGE, key)
    # Fingerprints: a classic, non-durable queue with a short TTL. Never a stream: nothing replays them.
    ch.queue_declare("ag.reid", durable=False, arguments=REID_ARGS)
    ch.queue_bind("ag.reid", EXCHANGE, "reid.#")


class Publisher(threading.Thread):
    """Alarm lifecycle -> ag.events / alarm.<cam>. Callers enqueue; one thread owns the connection."""

    def __init__(self, uri: str):
        super().__init__(name="alarm-publisher", daemon=True)
        self.uri, self._q = uri, queue.Queue(maxsize=10_000)

    def publish(self, routing_key: str, body: dict) -> None:
        if SITE_ID:  # hub and spoke: each record says which site it came from
            body.setdefault("site_id", SITE_ID)
        try:
            self._q.put_nowait((routing_key, body))
        except queue.Full:
            log.warning("alarm publish queue full; dropping %s", routing_key)

    def run(self) -> None:
        while True:
            try:
                conn = pika.BlockingConnection(pika.URLParameters(self.uri))
                ch = conn.channel()
                declare(ch)
                ch.confirm_delivery()
                while True:
                    try:
                        key, body = self._q.get(timeout=5)
                    except queue.Empty:
                        conn.process_data_events(0)
                        continue
                    ch.basic_publish(EXCHANGE, key, json.dumps(body, default=str).encode(),
                                     pika.BasicProperties(content_type="application/json", delivery_mode=2))
            except Exception as e:
                log.warning("RabbitMQ publisher: %s; reconnecting", e)
                threading.Event().wait(3)


class EventConsumer(threading.Thread):
    """Reads ag.zone-events from 'next' (new events only). Read-only: streams keep their messages."""

    def __init__(self, uri: str, book: AlarmBook):
        super().__init__(name="events", daemon=True)
        self.uri, self.book, self.connected = uri, book, False

    def run(self) -> None:
        while True:
            try:
                ch = pika.BlockingConnection(pika.URLParameters(self.uri)).channel()
                ch.basic_qos(prefetch_count=200)  # streams need a prefetch and manual acks

                def on(c, m, _p, body: bytes) -> None:
                    c.basic_ack(m.delivery_tag)
                    try:
                        self.book.on_event(json.loads(body))
                    except (KeyError, ValueError) as e:
                        log.warning("bad event: %s", e)

                ch.basic_consume("ag.zone-events", on, arguments={"x-stream-offset": "next"})
                self.connected = True
                log.info("consuming ag.zone-events")
                ch.start_consuming()
            except Exception as e:
                log.warning("RabbitMQ: %s; reconnecting", e)
            self.connected = False
            threading.Event().wait(3)


class ReidConsumer(threading.Thread):
    """Fingerprints from ag-vision -> the follower. Consumed (removed) from ag.reid as they arrive."""

    def __init__(self, uri: str, on_fingerprint):
        super().__init__(name="reid", daemon=True)
        self.uri, self.on_fingerprint = uri, on_fingerprint

    def run(self) -> None:
        while True:
            try:
                ch = pika.BlockingConnection(pika.URLParameters(self.uri)).channel()
                declare(ch)

                def on(_c, _m, _p, body: bytes) -> None:
                    try:
                        self.on_fingerprint(json.loads(body))
                    except (KeyError, ValueError) as e:
                        log.warning("bad fingerprint message: %s", e)

                ch.basic_consume("ag.reid", on, auto_ack=True)
                log.info("consuming ag.reid")
                ch.start_consuming()
            except Exception as e:
                log.warning("RabbitMQ (reid): %s; reconnecting", e)
            threading.Event().wait(3)


def alarm_history(uri: str, idle_s: float = 1.5, limit_s: float = 30.0) -> list[dict]:
    """Every alarm record still on the site's ag.alarm-events (7 days), oldest first: what a restarted console
    rebuilds its open alarms from. Reads until the stream has been quiet for idle_s; never acks anything away."""
    recs: list[dict] = []
    conn = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        ch = conn.channel()
        declare(ch)
        ch.basic_qos(prefetch_count=500)
        state = {"last": time.monotonic()}

        def on(c, m, _p, body: bytes) -> None:
            c.basic_ack(m.delivery_tag)
            state["last"] = time.monotonic()
            try:
                recs.append(json.loads(body))
            except ValueError:
                pass

        ch.basic_consume("ag.alarm-events", on, arguments={"x-stream-offset": "first"})
        start = time.monotonic()
        while time.monotonic() - state["last"] < idle_s and time.monotonic() - start < limit_s:
            conn.process_data_events(time_limit=0.2)
    finally:
        conn.close()
    return recs


def rabbit_uri() -> str | None:
    """AG_RABBIT_URI (dev), else the bound p.rabbitmq service (CF)."""
    if uri := os.environ.get("AG_RABBIT_URI"):
        return uri
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "rabbitmq" in svc.get("tags", []) or svc.get("label") == "p.rabbitmq":
                return svc["credentials"]["uri"]
    return None


class CameraStatus(threading.Thread):
    """Polls ag-vision /cams so the wall knows names, zones, fps and liveness.

    `vision_urls` is one base URL or several, comma-separated. A host name that resolves to several addresses
    is several ag-vision instances: on CF `ag-vision.apps.internal` has one address per instance (one camera
    each), so `cf scale` needs no change here. The console learns from /cams which one serves a camera and
    asks it for frames and clips."""

    def __init__(self, vision_urls: str, every_s: float = 2.0):
        super().__init__(name="cams", daemon=True)
        self.urls = [u.strip().rstrip("/") for u in vision_urls.split(",") if u.strip()]
        self.every = every_s
        self.cams: list[dict] = []
        self.reachable = False
        self._by_ep: dict[str, list[dict]] = {}  # last answer per instance, kept while it is away
        self._up: dict[str, bool] = {}
        self._where: dict[str, str] = {}  # cam -> instance base URL

    def url_for(self, cam: str) -> str:
        """Base URL of the ag-vision serving `cam` (the first one until it is known)."""
        return self._where.get(cam, self.urls[0])

    @staticmethod
    def _expand(url: str) -> list[str]:
        """One base URL per address the host resolves to (IPv4; an instance restarted elsewhere drops out)."""
        u = urllib.parse.urlsplit(url)
        try:
            ips = sorted({a[4][0] for a in socket.getaddrinfo(u.hostname, u.port or 80, socket.AF_INET,
                                                               socket.SOCK_STREAM)})
        except OSError:
            return [url]
        if len(ips) <= 1:
            return [url]
        return [f"{u.scheme}://{ip}:{u.port or 80}{u.path}" for ip in ips]

    def run(self) -> None:
        while True:
            eps = [e for url in self.urls for e in self._expand(url)]
            by, up = {e: self._by_ep[e] for e in eps if e in self._by_ep}, {}
            for e in eps:
                try:
                    with urllib.request.urlopen(e + "/cams", timeout=3) as r:
                        by[e], up[e] = json.load(r), True
                except Exception as ex:
                    if self._up.get(e, True):
                        log.warning("ag-vision %s unreachable: %s", e, ex)
                    up[e] = False
            where: dict[str, str] = {}
            cams: dict[str, dict] = {}
            for e in sorted(eps, key=lambda e: not up[e]):  # a live instance wins a camera over a stale answer
                for c in by.get(e, []):
                    if c["cam"] not in cams:
                        cams[c["cam"]], where[c["cam"]] = c, e
            self._by_ep, self._up, self._where = by, up, where
            self.cams = sorted(cams.values(), key=lambda c: [int(t) if t.isdigit() else t
                                                             for t in re.split(r"(\d+)", c["cam"])])
            self.reachable = bool(eps) and all(up.values())
            threading.Event().wait(self.every)


class HubLink(threading.Thread):
    """The site's link to the operations centre, as ag-uplink reports it (AG_UPLINK_URL). Without an uplink this
    is a single deployment and the link is always "up". The alarm path never asks: only what lives at the hub
    (Activity, Ask, zone editing, clip uploads) waits for it."""

    def __init__(self, url: str):
        super().__init__(name="hublink", daemon=True)
        self.url = url.rstrip("/")
        self.status: dict = {}

    @property
    def configured(self) -> bool:
        return bool(self.url)

    @property
    def up(self) -> bool:
        return not self.url or self.status.get("link") == "up"

    def set(self, up: bool) -> dict:
        req = urllib.request.Request(self.url + "/link", data=json.dumps({"up": up}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            self.status = json.load(r)
        return self.status

    def run(self) -> None:
        while self.url:
            try:
                with urllib.request.urlopen(self.url + "/status", timeout=3) as r:
                    self.status = json.load(r)
            except (OSError, ValueError):
                self.status = {"link": "unknown", "error": "ag-uplink is not answering"}
            threading.Event().wait(2)
