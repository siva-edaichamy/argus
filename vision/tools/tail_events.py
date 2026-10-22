"""Print zone events from the tw.zone-events stream, one line each; optionally save the VLM crops.

    python tools/tail_events.py                 # new events only, until Ctrl+C
    python tools/tail_events.py --from first    # replay the stream from the start (7-day retention)
    python tools/tail_events.py --crops DIR     # also write each enter event's crop as DIR/<track>.jpg
    python tools/tail_events.py --json          # full event JSON instead of one line

Reads TW_RABBIT_URI from the repo .env. Read-only: a stream consumer never removes messages.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path

import pika
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="offset", default="next", help="next | first | last")
    ap.add_argument("--crops", type=Path, help="directory to save enter-event crops")
    ap.add_argument("--json", action="store_true", help="print full events")
    ap.add_argument("--cam", help="only this camera, e.g. cam1")
    a = ap.parse_args()
    uri = os.environ.get("TW_RABBIT_URI") or sys.exit("TW_RABBIT_URI not set (repo .env)")
    if a.crops:
        a.crops.mkdir(parents=True, exist_ok=True)

    ch = pika.BlockingConnection(pika.URLParameters(uri)).channel()
    ch.basic_qos(prefetch_count=100)  # streams require a prefetch and manual acks

    def on(ch_, method, _props, body: bytes) -> None:
        ev = json.loads(body)
        ch_.basic_ack(method.delivery_tag)
        if a.cam and ev.get("cam_id") != a.cam:
            return
        crop = ev.pop("crop_jpeg_b64", None)
        if crop and a.crops:
            (a.crops / f"{ev['track_id']}.jpg").write_bytes(base64.b64decode(crop))
        if a.json:
            print(json.dumps(ev, indent=2))
        else:
            print(f"{ev['observed_at'][11:23]}  {ev['event_type']:<5}  {ev['cam_id']}  {ev['track_id']:<12}"
                  f"  {ev['zone_id']:<8}  h={ev['box_h_px']:>5}px  score={ev['score']:.2f}"
                  f"  dwell={ev['dwell_s']:>5}s{'  +crop' if crop else ''}", flush=True)

    ch.basic_consume("tw.zone-events", on, arguments={"x-stream-offset": a.offset})
    try:
        ch.start_consuming()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
