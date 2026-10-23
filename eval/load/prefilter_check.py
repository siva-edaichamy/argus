"""Does the CPU prefilter lose alarms? Replays footage with it off and on and compares zone events.

    python eval/load/prefilter_check.py [--seconds 300] [--fps 5] [--zones-url http://127.0.0.1:8095/api/zones]

Each camera's loop is decoded once, as fast as possible, at --fps. Every frame goes to the detector
(the "off" run); the "on" run uses the same detections, but only on the frames its prefilter would
have sent, with its own tracker. Zone events are matched by camera, zone and kind within --slack seconds.
Zones come from the console when it is up (the drawn zones, schedules forced to always), else cameras.yaml.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "vision"))

import av  # noqa: E402

from ag_vision import config  # noqa: E402
from ag_vision.detect import Detector  # noqa: E402
from ag_vision.prefilter import MotionPrefilter, PrefilterSettings  # noqa: E402
from ag_vision.track import Tracker  # noqa: E402
from ag_vision.zones import Policy, Zone, ended, excluded, gate  # noqa: E402

NOON = datetime(2026, 10, 22, 12, 0)


def console_zones(url: str) -> dict[str, list[Zone]] | None:
    try:
        d = json.loads(urllib.request.urlopen(url, timeout=5).read())
    except Exception:
        return None
    pol = {p["policy_id"]: p for p in d["policies"]}
    out: dict[str, list[Zone]] = {}
    for z in d["zones"]:
        if not z.get("enabled", True) or z.get("retired"):
            continue
        p = pol.get(z.get("policy_id"), {})
        policy = Policy(p.get("policy_id", "none"), p.get("name", ""), {"mode": "always"},
                        float(p.get("dwell_s", 1.0)), float(p.get("min_height_px", 0)), float(p.get("min_score", 0)))
        out.setdefault(z["cam_id"], []).append(Zone(z["zone_id"], z["name"], [tuple(q) for q in z["points"]],
                                                    kind=z["kind"], direction=int(z.get("direction", 1)), policy=policy))
    return out


class Run:
    def __init__(self, cam_id: str, zones: list[Zone], prefilter: MotionPrefilter | None):
        self.tracker, self.zones, self.prefilter = Tracker(cam_id), zones, prefilter
        self.events: list[tuple[str, str, float]] = []
        self.calls = 0

    def step(self, rgb, dets, t: float) -> bool:
        if self.prefilter and not self.prefilter.wants(rgb, self.zones, bool(self.tracker.tracks), t):
            return False
        self.calls += 1
        h, w = rgb.shape[:2]
        keep = [d for d in dets if not excluded(self.zones, (d.x0 + d.x1) / 2 / w, min(d.y1 / h, 0.999))]
        live, gone = self.tracker.update(keep, t)
        for tr in live:
            self.events += [(k, z.zone_id, t) for k, z in gate(tr, self.zones, (w, h), t, NOON)]
        for tr in gone:
            self.events += [(k, z.zone_id, t) for k, z in ended(tr, self.zones)]
        return True


def match(a: list, b: list, slack: float) -> tuple[int, list, list]:
    """Greedy one-to-one match on (kind, zone) within slack seconds -> (matched, only_a, only_b)."""
    left, only_a, hit = list(b), [], 0
    for e in a:
        best = min((x for x in left if x[0] == e[0] and x[1] == e[1] and abs(x[2] - e[2]) <= slack),
                   key=lambda x: abs(x[2] - e[2]), default=None)
        if best is None:
            only_a.append(e)
        else:
            left.remove(best)
            hit += 1
    return hit, only_a, left


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--fps", type=float, default=5)
    ap.add_argument("--slack", type=float, default=2.0)
    ap.add_argument("--zones-url", default="http://127.0.0.1:8095/api/zones")
    a = ap.parse_args()
    s = config.load()
    det = Detector(s.triton_url or "127.0.0.1:8001", threshold=s.det_threshold)
    drawn = console_zones(a.zones_url)
    ps = PrefilterSettings.from_env()
    print(f"zones from {'console' if drawn else 'cameras.yaml'}; prefilter {ps}")
    total = {"frames": 0, "calls_on": 0, "enter_off": 0, "enter_on": 0, "missed": 0, "extra": 0}
    for cam in s.cameras:
        zones = (drawn or {}).get(cam.id) or cam.zones
        off, pf = Run(cam.id, zones, None), MotionPrefilter(ps)
        on = Run(cam.id, zones, pf)
        frames, next_due, quiet, quiet_skipped = 0, 0.0, 0, 0
        with av.open(cam.url) as c:
            st = c.streams.video[0]
            st.thread_type = "AUTO"
            for f in c.decode(st):
                t = float(f.time)
                if t > a.seconds:
                    break
                if t < next_due:
                    continue
                next_due += 1 / a.fps
                rgb = f.to_ndarray(format="rgb24")
                dets = det(rgb)
                empty = not off.tracker.tracks and not dets  # nobody in view: what a quiet perimeter looks like
                off.step(rgb, dets, t)
                sent = on.step(rgb, dets, t)
                frames += 1
                quiet += empty
                quiet_skipped += empty and not sent
        for r in (off, on):  # close what is still open at the end of the clip
            for tr in r.tracker.tracks:
                r.events += [(k, z.zone_id, a.seconds) for k, z in ended(tr, r.zones)]
        eo = [e for e in off.events if e[0] == "enter"]
        en = [e for e in on.events if e[0] == "enter"]
        hit, missed, extra = match(eo, en, a.slack)
        lag = [min(abs(x[2] - e[2]) for x in en if x[1] == e[1]) for e in eo if any(x[1] == e[1] for x in en)]
        print(json.dumps({"cam": cam.id, "mode": cam.mode, "frames": frames,
                          "gpu_calls_on": on.calls, "skipped_pct": round(100 * (1 - on.calls / frames), 1),
                          "prefilter_ms": round(pf.ms, 2), "quiet_pct": round(100 * quiet / frames, 1),
                          "quiet_skipped_pct": round(100 * quiet_skipped / quiet, 1) if quiet else None, "alarms_off": len(eo), "alarms_on": len(en),
                          "matched": hit, "missed": [(z, round(t, 1)) for _, z, t in missed],
                          "extra": [(z, round(t, 1)) for _, z, t in extra],
                          "max_shift_s": round(max(lag), 2) if lag else None}), flush=True)
        total["frames"] += frames; total["calls_on"] += on.calls
        total["enter_off"] += len(eo); total["enter_on"] += len(en)
        total["missed"] += len(missed); total["extra"] += len(extra)
        total["quiet"] = total.get("quiet", 0) + quiet
        total["quiet_skipped"] = total.get("quiet_skipped", 0) + quiet_skipped
    total["skipped_pct"] = round(100 * (1 - total["calls_on"] / max(1, total["frames"])), 1)
    total["quiet_skipped_pct"] = round(100 * total.get("quiet_skipped", 0) / max(1, total.get("quiet", 0)), 1)
    print("TOTAL " + json.dumps(total), flush=True)
    os._exit(0)


if __name__ == "__main__":
    main()
