"""Fetch the MEVA clips and annotations for the five simulated cameras.

Downloads anonymously from the public MEVA bucket, transcodes each camera to a
D1 H.264 loop (``<cam>.mp4``) for tw-cams, and keeps the original annotations
as ground truth for the Gold evaluation tables.

Footage stays outside the repo (and outside OneDrive): ``TW_FOOTAGE_DIR``,
default ``%LOCALAPPDATA%/terriwatch/footage`` or ``~/.cache/terriwatch/footage``.

MEVA is (c) Kitware Inc. and IARPA, licensed CC-BY-4.0.

    uv run --with av --with pyyaml python eval/fetch_meva.py [--skip-transcode]
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import urllib.request
from fractions import Fraction
from pathlib import Path

import yaml

log = logging.getLogger("fetch_meva")
HERE = Path(__file__).resolve().parent


def footage_dir() -> Path:
    if env := os.environ.get("TW_FOOTAGE_DIR"):
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    return Path(base, "terriwatch", "footage") if base else Path.home() / ".cache" / "terriwatch" / "footage"


def list_keys(bucket: str, prefix: str) -> list[str]:
    url = f"https://{bucket}.s3.amazonaws.com/?list-type=2&prefix={prefix}"
    with urllib.request.urlopen(url, timeout=60) as r:
        return re.findall(r"<Key>([^<]+)</Key>", r.read().decode())


def download(bucket: str, key: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        log.info("have %s", dest.name)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    log.info("get  %s", key)
    urllib.request.urlretrieve(f"https://{bucket}.s3.amazonaws.com/{key}", tmp)
    tmp.replace(dest)
    return dest


def pick_encoder() -> str:
    import av

    for name in ("libopenh264", "libx264", "h264"):
        try:
            av.codec.Codec(name, "w")
            return name
        except Exception:
            continue
    return "mpeg4"


def transcode(sources: list[Path], out: Path, width: int, height: int, fps: int) -> None:
    """Concatenate ``sources`` into one D1 loop at ``fps``, dropping frames to resample."""
    import av

    encoder = pick_encoder()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    with av.open(str(tmp), "w") as dst:
        stream = dst.add_stream(encoder, rate=fps)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.bit_rate = 1_500_000
        n_out = 0
        for src in sources:
            with av.open(str(src)) as inp:
                vin = inp.streams.video[0]
                in_fps = float(vin.average_rate or 30)
                step, acc = in_fps / fps, 0.0
                for frame in inp.decode(vin):
                    acc += 1
                    if acc < step:
                        continue
                    acc -= step
                    f = frame.reformat(width=width, height=height, format="yuv420p")
                    f.pts, f.time_base = n_out, Fraction(1, fps)
                    n_out += 1
                    for pkt in stream.encode(f):
                        dst.mux(pkt)
        for pkt in stream.encode():
            dst.mux(pkt)
    tmp.replace(out)
    log.info("wrote %s (%s, %d frames)", out.name, encoder, n_out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=HERE / "meva_cameras.yaml", type=Path)
    ap.add_argument("--skip-transcode", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    cfg = yaml.safe_load(args.config.read_text())
    bucket, date, hour = cfg["bucket"], cfg["date"], cfg["hour"]
    root = footage_dir()
    raw, loops, truth = root / "raw", root / "loops", root / "annotations"
    log.info("footage dir: %s", root)

    videos = list_keys(bucket, f"{cfg['drop']}/{date}/{hour}/")
    notes = list_keys(bucket, f"{cfg['annotations_prefix']}/{date}/{hour}/")

    for cam in cfg["cameras"]:
        clips = []
        for start in cfg["clip_starts"]:
            pat = f"{date}.{start}-"
            key = next((k for k in videos if pat in k and f".{cam['meva']}." in k), None)
            if key is None:
                log.warning("%s: no clip starting %s", cam["meva"], start)
                continue
            clips.append(download(bucket, key, raw / Path(key).name))
            for note in (k for k in notes if pat in k and f".{cam['meva']}." in k):
                download(bucket, note, truth / Path(note).name)
        if clips and not args.skip_transcode:
            out = loops / f"{cam['cam']}.mp4"
            if not out.exists():
                tc = cfg["transcode"]
                transcode(clips, out, tc["width"], tc["height"], tc["fps"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
