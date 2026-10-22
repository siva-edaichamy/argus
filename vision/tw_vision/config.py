"""Settings from env (dev: repo-root .env; CF: VCAP_SERVICES + manifest env)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parents[2]
load_dotenv(REPO / ".env")


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    mode: str  # "eo" | "ir"
    url: str  # file path or rtsp:// URL


@dataclass(frozen=True)
class Settings:
    cameras: list[Camera]
    fps: float
    rabbit_uri: str | None
    triton_url: str | None
    jpeg_quality: int


def _footage_dir() -> Path:
    if env := os.environ.get("TW_FOOTAGE_DIR"):
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    return Path(base, "terriwatch", "footage") if base else Path.home() / ".cache" / "terriwatch" / "footage"


def _rabbit_uri() -> str | None:
    if uri := os.environ.get("TW_RABBIT_URI"):
        return uri
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "rabbitmq" in svc.get("tags", []) or svc.get("label") == "p.rabbitmq":
                return svc["credentials"]["uri"]
    return None


def _selected(all_cams: list[Camera]) -> list[Camera]:
    """TW_CAMERAS=cam1,cam3 | all (dev default). On CF each instance takes one camera by index."""
    if "CF_INSTANCE_INDEX" in os.environ and "TW_CAMERAS" not in os.environ:
        return [all_cams[int(os.environ["CF_INSTANCE_INDEX"]) % len(all_cams)]]
    want = os.environ.get("TW_CAMERAS", "all")
    return all_cams if want == "all" else [c for c in all_cams if c.id in want.split(",")]


def load() -> Settings:
    source = os.environ.get("TW_SOURCE", "rtsp" if "VCAP_APPLICATION" in os.environ else "file")
    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "cameras.yaml").read_text())
    cams = [
        Camera(c["id"], c["name"], c["mode"], str(_footage_dir() / c["file"]) if source == "file" else c["rtsp"])
        for c in raw["cameras"]
    ]
    return Settings(
        cameras=_selected(cams),
        fps=float(os.environ.get("TW_FPS", "10")),
        rabbit_uri=_rabbit_uri(),
        triton_url=os.environ.get("TRITON_URL"),
        jpeg_quality=int(os.environ.get("TW_JPEG_QUALITY", "80")),
    )
