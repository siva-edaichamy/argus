"""Settings from env (dev: repo-root .env; CF: VCAP_SERVICES + manifest env)."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

from zoneinfo import ZoneInfo

from .prefilter import PrefilterSettings, enabled_by_env
from .reid import Link
from .reid import enabled_by_env as reid_by_env
from .zones import FULL_FRAME, Policy, Zone

REPO = Path(__file__).resolve().parents[2]
load_dotenv(REPO / ".env")


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    mode: str  # "eo" | "ir"
    url: str  # file path or rtsp:// URL
    zones: list[Zone] = field(default_factory=lambda: [FULL_FRAME])
    prefilter: bool | None = None  # per-camera override of AG_PREFILTER; None = follow the setting
    max_width: int | None = None   # per-camera override of AG_MAX_WIDTH (a handoff camera keeps 1280)
    links: tuple[Link, ...] = ()    # cameras a person can walk to from here (cameras.yaml `links`)


@dataclass(frozen=True)
class Settings:
    cameras: list[Camera]
    fps: float
    rabbit_uri: str | None
    triton_url: str | None
    jpeg_quality: int
    det_threshold: float
    site_tz: ZoneInfo  # zone schedules ("after hours") are evaluated in the site's local time
    prefilter: bool = False  # AG_PREFILTER: CPU motion prefilter in front of the GPU (off = every frame to the GPU)
    prefilter_settings: PrefilterSettings = field(default_factory=PrefilterSettings)
    reid: bool = True  # AG_REID: fingerprints for following people between linked cameras
    clip_buffer_s: float = 60.0  # AG_CLIP_BUFFER_S: seconds of each camera's video kept for alarm clips (0 = off)


def _footage_dir() -> Path:
    if env := os.environ.get("AG_FOOTAGE_DIR"):
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    return Path(base, "argus", "footage") if base else Path.home() / ".cache" / "argus" / "footage"


def _rabbit_uri() -> str | None:
    if uri := os.environ.get("AG_RABBIT_URI"):
        return uri
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "rabbitmq" in svc.get("tags", []) or svc.get("label") == "p.rabbitmq":
                return svc["credentials"]["uri"]
    return None


def _resolve(value: str) -> str:
    """`env:NAME` -> the value of NAME from .env / the environment. Camera URLs carry credentials,
    so real ones live in .env and cameras.yaml only names the variable."""
    if isinstance(value, str) and value.startswith("env:"):
        name = value[4:]
        if not os.environ.get(name):
            raise KeyError(f"{name} is not set (add it to .env)")
        return os.environ[name]
    return value


def _url(c: dict, default_source: str) -> str:
    """Per camera: `source: rtsp|file` overrides AG_SOURCE, so a real camera can run beside the MEVA loops."""
    source = c.get("source", default_source)
    if source == "rtsp":
        return _resolve(c["rtsp"])
    return str(_footage_dir() / c["file"])


def _flag(v) -> bool | None:
    """cameras.yaml `prefilter:` -> True/False, or None when absent (YAML reads a bare on/off as a bool)."""
    if v is None or isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("on", "1", "true", "yes")


def _selected(all_cams: list[Camera]) -> list[Camera]:
    """AG_CAMERAS=cam1,cam3 | all (dev default). On CF each instance takes one camera by index; an instance
    past the last camera serves none (two instances on one camera would raise every alarm twice)."""
    if "CF_INSTANCE_INDEX" in os.environ and "AG_CAMERAS" not in os.environ:
        i = int(os.environ["CF_INSTANCE_INDEX"])
        if i >= len(all_cams):
            logging.getLogger(__name__).warning("instance %d: only %d cameras, serving none", i, len(all_cams))
            return []
        return [all_cams[i]]
    want = os.environ.get("AG_CAMERAS", "all")
    return all_cams if want == "all" else [c for c in all_cams if c.id in want.split(",")]


def _links(raw: list[dict]) -> dict[str, tuple[Link, ...]]:
    """cameras.yaml `links`: each entry joins two cameras both ways with a walking window in seconds."""
    out: dict[str, list[Link]] = {}
    for e in raw or []:
        a, b = e["cams"]
        lo, hi = (float(v) for v in e["walk_s"])
        out.setdefault(a, []).append(Link(b, lo, hi))
        out.setdefault(b, []).append(Link(a, lo, hi))
    return {k: tuple(v) for k, v in out.items()}


def load() -> Settings:
    source = os.environ.get("AG_SOURCE", "rtsp" if "VCAP_APPLICATION" in os.environ else "file")
    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "cameras.yaml").read_text())
    default = Policy(dwell_s=float(os.environ.get("AG_DWELL_S", "1.0")))
    links = _links(raw.get("links"))
    cams = []
    for c in raw["cameras"]:
        try:
            url = _url(c, source)
        except KeyError as e:  # one misconfigured camera must not stop the others
            logging.getLogger(__name__).error("%s skipped: %s", c["id"], e)
            continue
        cams.append(Camera(c["id"], c["name"], c["mode"], url,
                           [Zone(z["id"], z["name"], [tuple(p) for p in z["polygon"]], policy=default)
                            for z in c.get("zones", [])] or [FULL_FRAME], _flag(c.get("prefilter")),
                           int(c["max_width"]) if c.get("max_width") else None, links.get(c["id"], ())))
    return Settings(
        cameras=_selected(cams),
        fps=float(os.environ.get("AG_FPS", "10")),
        rabbit_uri=_rabbit_uri(),
        triton_url=os.environ.get("TRITON_URL"),
        jpeg_quality=int(os.environ.get("AG_JPEG_QUALITY", "80")),
        det_threshold=float(os.environ.get("AG_DET_THRESHOLD", "0.35")),
        site_tz=ZoneInfo(os.environ.get("AG_SITE_TZ", "America/New_York")),
        prefilter=enabled_by_env(),
        prefilter_settings=PrefilterSettings.from_env(),
        reid=reid_by_env(),
        clip_buffer_s=float(os.environ.get("AG_CLIP_BUFFER_S", "60")),
    )
