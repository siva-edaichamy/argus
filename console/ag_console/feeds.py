"""Background inputs: zone events from the RabbitMQ stream, camera status from ag-vision."""

from __future__ import annotations

import json
import logging
import queue
import threading
import urllib.request

import pika

from .alarms import AlarmBook

log = logging.getLogger(__name__)
EXCHANGE = "ag.events"
STREAM_ARGS = {"x-queue-type": "stream", "x-max-age": "7D"}  # must match ag-vision's declarations


def declare(ch) -> None:
    """Every stream the console touches. Idempotent; arguments match ag_vision.bus."""
    ch.exchange_declare(EXCHANGE, "topic", durable=True)
    for q, key in (("ag.zone-events", "zone.#"), ("ag.tracks", "track.#"), ("ag.alarm-events", "alarm.#"),
                     ("ag.config", "config.#")):
        ch.queue_declare(q, durable=True, arguments=STREAM_ARGS)
        ch.queue_bind(q, EXCHANGE, key)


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


class CameraStatus(threading.Thread):
    """Polls ag-vision /cams so the wall knows names, zones, fps and liveness."""

    def __init__(self, vision_url: str, every_s: float = 2.0):
        super().__init__(name="cams", daemon=True)
        self.url, self.every = vision_url.rstrip("/") + "/cams", every_s
        self.cams: list[dict] = []
        self.reachable = False

    def run(self) -> None:
        while True:
            try:
                with urllib.request.urlopen(self.url, timeout=3) as r:
                    self.cams, self.reachable = json.load(r), True
            except Exception as e:
                if self.reachable:
                    log.warning("ag-vision unreachable: %s", e)
                self.reachable = False
            threading.Event().wait(self.every)
