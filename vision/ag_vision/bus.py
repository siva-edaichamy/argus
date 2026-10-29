"""RabbitMQ publishing. Events only, never video.

Topology (declared idempotently):
  exchange  ag.events (topic)
    zone.<cam>    -> stream queue ag.zone-events   (replayable; SCDF and Greenplum read it)
    track.<cam>   -> stream queue ag.tracks        (one summary per person tracked, at track end)
    health.<cam>  -> classic queue ag.camera-health (latest-state, 1 min TTL)
    config.zones  -> stream queue ag.config        (zone configuration from the console; read from "last")
    reid.<cam>    -> classic queue ag.reid         (appearance fingerprints for the console's follower:
                                                    transient, 2 min TTL; never a stream, never stored)
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading

import pika

log = logging.getLogger(__name__)
SITE_ID = os.environ.get("AG_SITE_ID", "")  # empty: a single deployment with no hub
EXCHANGE = "ag.events"
REID_ARGS = {"x-message-ttl": 120_000, "x-max-length": 2_000}  # must match ag_console.feeds


def declare(ch) -> None:
    ch.exchange_declare(EXCHANGE, "topic", durable=True)
    ch.queue_declare("ag.zone-events", durable=True,
                     arguments={"x-queue-type": "stream", "x-max-age": "7D"})
    ch.queue_bind("ag.zone-events", EXCHANGE, "zone.#")
    ch.queue_declare("ag.tracks", durable=True, arguments={"x-queue-type": "stream", "x-max-age": "7D"})
    ch.queue_bind("ag.tracks", EXCHANGE, "track.#")
    ch.queue_declare("ag.config", durable=True, arguments={"x-queue-type": "stream", "x-max-age": "7D"})
    ch.queue_bind("ag.config", EXCHANGE, "config.#")
    ch.queue_declare("ag.camera-health", durable=True, arguments={"x-message-ttl": 60_000})
    ch.queue_bind("ag.camera-health", EXCHANGE, "health.#")
    ch.queue_declare("ag.reid", durable=False, arguments=REID_ARGS)
    ch.queue_bind("ag.reid", EXCHANGE, "reid.#")


class Publisher:
    """Thread-safe: callers enqueue, one thread owns the pika connection (pika is not thread-safe)."""

    def __init__(self, uri: str | None):
        self._q: queue.Queue[tuple[str, dict]] = queue.Queue(maxsize=10_000)
        self._uri = uri
        if uri:
            threading.Thread(target=self._run, name="publisher", daemon=True).start()
        else:
            log.warning("no RabbitMQ configured (AG_RABBIT_URI / VCAP_SERVICES); events are dropped")

    def publish(self, routing_key: str, body: dict) -> None:
        if SITE_ID:  # hub and spoke: the hub keeps every site's record, so each message says where it came from
            body.setdefault("site_id", SITE_ID)
        if self._uri:
            try:
                self._q.put_nowait((routing_key, body))
            except queue.Full:
                log.warning("publish queue full; dropping %s", routing_key)

    def _run(self) -> None:
        while True:
            try:
                conn = pika.BlockingConnection(pika.URLParameters(self._uri))
                # A broker in a resource alarm (disk, memory) blocks publishers: basic_publish then waits
                # forever without an error, and no event leaves. Say so in the log (it cost an afternoon).
                conn.add_on_connection_blocked_callback(
                    lambda _c, frame: log.error("RabbitMQ is blocking publishers (%s): events are held back",
                                                getattr(frame.method, "reason", "resource alarm")))
                conn.add_on_connection_unblocked_callback(lambda _c, _f: log.warning("RabbitMQ unblocked publishers"))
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
                    # fingerprints are transient (delivery_mode 1): a broker restart forgets them, as it should
                    ch.basic_publish(EXCHANGE, key, json.dumps(body, default=str).encode(),
                                     pika.BasicProperties(content_type="application/json",
                                                          delivery_mode=1 if key.startswith("reid.") else 2))
            except Exception as e:  # reconnect on any broker/network failure
                log.warning("RabbitMQ: %s; reconnecting", e)
                threading.Event().wait(3)


class ConfigListener(threading.Thread):
    """Zone configuration from the console. Starts at the stream's last chunk, so a restart picks up the
    current zones without a database connection; every later message is applied as it arrives."""

    def __init__(self, uri: str, on_config):
        super().__init__(name="config", daemon=True)
        self.uri, self.on_config = uri, on_config

    def run(self) -> None:
        while True:
            try:
                ch = pika.BlockingConnection(pika.URLParameters(self.uri)).channel()
                declare(ch)
                ch.basic_qos(prefetch_count=20)

                def on(c, m, _p, body: bytes) -> None:
                    c.basic_ack(m.delivery_tag)
                    try:
                        self.on_config(json.loads(body))
                    except Exception as e:  # a bad config must never take the cameras down
                        log.warning("ignoring zone config: %s", e)

                ch.basic_consume("ag.config", on, arguments={"x-stream-offset": "last"})
                log.info("listening for zone config on ag.config")
                ch.start_consuming()
            except Exception as e:
                log.warning("config listener: %s; reconnecting", e)
                threading.Event().wait(3)
