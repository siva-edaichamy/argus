"""Background inputs: zone events from the RabbitMQ stream, camera status from tw-vision."""

from __future__ import annotations

import json
import logging
import threading
import urllib.request

import pika

from .alarms import AlarmBook

log = logging.getLogger(__name__)


class EventConsumer(threading.Thread):
    """Reads tw.zone-events from 'next' (new events only). Read-only: streams keep their messages."""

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

                ch.basic_consume("tw.zone-events", on, arguments={"x-stream-offset": "next"})
                self.connected = True
                log.info("consuming tw.zone-events")
                ch.start_consuming()
            except Exception as e:
                log.warning("RabbitMQ: %s; reconnecting", e)
            self.connected = False
            threading.Event().wait(3)


class CameraStatus(threading.Thread):
    """Polls tw-vision /cams so the wall knows names, zones, fps and liveness."""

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
                    log.warning("tw-vision unreachable: %s", e)
                self.reachable = False
            threading.Event().wait(self.every)
