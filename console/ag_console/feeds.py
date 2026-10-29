"""Background inputs: zone events from the RabbitMQ stream, camera status from ag-vision."""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import urllib.request

import pika

from .alarms import AlarmBook

log = logging.getLogger(__name__)
EXCHANGE = "ag.events"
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

    `vision_urls` is one base URL or several, comma-separated: on CF each ag-vision app carries its own
    cameras' footage, so the console learns from /cams which one serves a camera and asks it for frames."""

    def __init__(self, vision_urls: str, every_s: float = 2.0):
        super().__init__(name="cams", daemon=True)
        self.urls = [u.strip().rstrip("/") for u in vision_urls.split(",") if u.strip()]
        self.every = every_s
        self.cams: list[dict] = []
        self.reachable = False
        self._by_url: dict[str, list[dict]] = {}  # last answer per ag-vision, kept while it is away
        self._up: dict[str, bool] = {}

    def url_for(self, cam: str) -> str:
        """Base URL of the ag-vision serving `cam` (the first one until it is known)."""
        for url, cs in self._by_url.items():
            if any(c["cam"] == cam for c in cs):
                return url
        return self.urls[0]

    def run(self) -> None:
        while True:
            for url in self.urls:
                try:
                    with urllib.request.urlopen(url + "/cams", timeout=3) as r:
                        self._by_url[url], self._up[url] = json.load(r), True
                except Exception as e:
                    if self._up.get(url, True):
                        log.warning("ag-vision %s unreachable: %s", url, e)
                    self._up[url] = False
            self.cams = [c for url in self.urls for c in self._by_url.get(url, [])]
            self.reachable = all(self._up.get(url) for url in self.urls)
            threading.Event().wait(self.every)
