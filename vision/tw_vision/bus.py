"""RabbitMQ publishing. Events only, never video.

Topology (declared idempotently):
  exchange  tw.events (topic)
    zone.<cam>    -> stream queue tw.zone-events   (replayable; SCDF and Greenplum read it)
    track.<cam>   -> stream queue tw.tracks        (one summary per person tracked, at track end)
    health.<cam>  -> classic queue tw.camera-health (latest-state, 1 min TTL)
"""

from __future__ import annotations

import json
import logging
import queue
import threading

import pika

log = logging.getLogger(__name__)
EXCHANGE = "tw.events"


def declare(ch) -> None:
    ch.exchange_declare(EXCHANGE, "topic", durable=True)
    ch.queue_declare("tw.zone-events", durable=True,
                     arguments={"x-queue-type": "stream", "x-max-age": "7D"})
    ch.queue_bind("tw.zone-events", EXCHANGE, "zone.#")
    ch.queue_declare("tw.tracks", durable=True, arguments={"x-queue-type": "stream", "x-max-age": "7D"})
    ch.queue_bind("tw.tracks", EXCHANGE, "track.#")
    ch.queue_declare("tw.camera-health", durable=True, arguments={"x-message-ttl": 60_000})
    ch.queue_bind("tw.camera-health", EXCHANGE, "health.#")


class Publisher:
    """Thread-safe: callers enqueue, one thread owns the pika connection (pika is not thread-safe)."""

    def __init__(self, uri: str | None):
        self._q: queue.Queue[tuple[str, dict]] = queue.Queue(maxsize=10_000)
        self._uri = uri
        if uri:
            threading.Thread(target=self._run, name="publisher", daemon=True).start()
        else:
            log.warning("no RabbitMQ configured (TW_RABBIT_URI / VCAP_SERVICES); events are dropped")

    def publish(self, routing_key: str, body: dict) -> None:
        if self._uri:
            try:
                self._q.put_nowait((routing_key, body))
            except queue.Full:
                log.warning("publish queue full; dropping %s", routing_key)

    def _run(self) -> None:
        while True:
            try:
                conn = pika.BlockingConnection(pika.URLParameters(self._uri))
                ch = conn.channel()
                declare(ch)
                ch.confirm_delivery()
                log.info("connected to RabbitMQ")
                while True:
                    try:
                        key, body = self._q.get(timeout=5)
                    except queue.Empty:
                        conn.process_data_events(0)
                        continue
                    ch.basic_publish(EXCHANGE, key, json.dumps(body, default=str).encode(),
                                     pika.BasicProperties(content_type="application/json", delivery_mode=2))
            except Exception as e:  # reconnect on any broker/network failure
                log.warning("RabbitMQ: %s; reconnecting", e)
                threading.Event().wait(3)
