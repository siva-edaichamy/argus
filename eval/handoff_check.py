"""Run the handoff path offline on the cam6/cam7 loops and show what it links.

    cd vision && $VENV/vision/Scripts/python ../eval/handoff_check.py [--fps 10] [--minutes 10]

Same code as live: RF-DETR on Triton, our tracker, the worker's crop sampling (ag_vision.reid.CropBook),
OSNet-AIN on Triton, and the console's matcher (ag_console.follow.Follower) with the cameras.yaml links.
The loops are read as fast as Triton allows, with clip time standing in for wall time (the two loops are
cut to the same seconds). Writes links.json and one picture per link (left: leaving, right: arriving) to
%LOCALAPPDATA%/argus/research/handoff_check, for a person to check by eye. There is no ground truth here;
MEVID has no timestamps (eval/reid_research.md).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "vision"), str(REPO / "console")]

from ag_vision import config  # noqa: E402
from ag_vision.detect import Detector  # noqa: E402
from ag_vision.reid import EARLY_AT, CropBook, Embedder  # noqa: E402
from ag_vision.track import Tracker  # noqa: E402
from ag_console.follow import Follower  # noqa: E402

BASE = datetime(2018, 3, 7, 22, 0, 5, tzinfo=UTC)  # 17:00:05 local, where the sync group starts


def frames(path: str, fps: float, minutes: float):
    with av.open(path) as c:
        s = c.streams.video[0]
        s.thread_type = "AUTO"
        due = 0.0
        for f in c.decode(s):
            t = float(f.time)
            if t > minutes * 60:
                return
            if t >= due:
                due += 1 / fps
                yield t, f.to_ndarray(format="rgb24")


def run_camera(cam, fps: float, minutes: float, det: Detector, emb: Embedder) -> list[tuple[float, dict]]:
    """(clip second, fingerprint message) for every early and final fingerprint, as the worker sends them."""
    tracker, book, out, best = Tracker(cam.id), CropBook(), [], {}
    links = [{"to": l.to, "min_s": l.min_s, "max_s": l.max_s} for l in cam.links]

    def msg(t, kind, now):
        crops = book.crops(t.track_id) if kind == "early" else book.pop(t.track_id)
        if not crops:
            return
        out.append((now, {"track_id": t.track_id, "cam_id": cam.id, "cam_name": cam.name, "kind": kind,
                          "first_seen": BASE + timedelta(seconds=t.first_seen),
                          "last_seen": BASE + timedelta(seconds=t.last_seen if kind == "final" else now),
                          "ended": kind == "final", "links": links, "crops": len(crops),
                          "fingerprint": __import__("base64").b64encode(emb(crops).astype(np.float16).tobytes()).decode(),
                          "_crop": best.get(t.track_id)}))

    n = 0
    for now, rgb in frames(cam.url, fps, minutes):
        live, gone = tracker.update(det(rgb), now)
        for t in live:
            if t.height >= t.best_h - 0.5:
                x0, y0, x1, y1 = (int(max(0, v)) for v in t.box)
                best[t.track_id] = rgb[y0:y1, x0:x1].copy()
            if book.offer(t.track_id, t.box, [o.box for o in live if o is not t], rgb, now) >= EARLY_AT \
                    and not book.tracks[t.track_id].early_sent:
                book.tracks[t.track_id].early_sent = True
                msg(t, "early", now)
        for t in gone:
            msg(t, "final", now)
        n += 1
    print(json.dumps({"cam": cam.id, "frames": n, "fingerprints": len(out),
                      "tracks_fingerprinted": len({m["track_id"] for _, m in out})}), flush=True)
    return out


def sheet(a: np.ndarray | None, b: np.ndarray | None, caption: str, path: Path) -> None:
    tiles = [Image.fromarray(x).resize((max(1, int(x.shape[1] * 256 / x.shape[0])), 256)) if x is not None
             and x.size else Image.new("RGB", (128, 256)) for x in (a, b)]
    img = Image.new("RGB", (sum(t.width for t in tiles) + 30, 290), (20, 20, 20))
    img.paste(tiles[0], (10, 30))
    img.paste(tiles[1], (20 + tiles[0].width, 30))
    ImageDraw.Draw(img).text((10, 8), caption, fill=(240, 240, 240))
    img.save(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fps", type=float, default=10)
    ap.add_argument("--minutes", type=float, default=10)
    a = ap.parse_args()
    s = config.load()
    cams = [c for c in s.cameras if c.links]
    det, emb = Detector(s.triton_url, threshold=s.det_threshold), Embedder(s.triton_url)
    det.warmup()
    emb.warmup()
    msgs = sorted((m for c in cams for m in run_camera(c, a.fps, a.minutes, det, emb)), key=lambda x: x[0])

    out = Path(os.environ["LOCALAPPDATA"], "argus", "research", "handoff_check")
    out.mkdir(parents=True, exist_ok=True)
    for p in out.glob("*.jpg"):
        p.unlink()
    crops = {m["track_id"]: m.pop("_crop") for _, m in msgs}
    clock = [0.0]
    made = []
    f = Follower(made.append, clock=lambda: clock[0])
    for now, m in msgs:
        clock[0] = now
        f.on_fingerprint(m)
        f.expire()
    rows = []
    for i, h in enumerate(made, 1):
        r = h.record()
        rows.append(r)
        sheet(crops.get(h.from_track), crops.get(h.to_track),
              f"{i}: {h.from_cam}->{h.to_cam} walk {h.walk_s:.0f}s sim {h.similarity:.2f} "
              f"next {h.runner_up if h.runner_up is None else round(h.runner_up, 2)} of {h.candidates}",
              out / f"link_{i:02d}.jpg")
    (out / "links.json").write_text(json.dumps(rows, indent=1))
    print(json.dumps({"links": len(made), "threshold": f.threshold, "margin": f.margin,
                      "walk_s": [h.walk_s for h in made], "sim": [round(h.similarity, 2) for h in made]}))


if __name__ == "__main__":
    main()
