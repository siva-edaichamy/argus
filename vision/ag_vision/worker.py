"""One thread per camera: read → detect (Triton) → track → zone gate → publish; keep the annotated JPEG."""

from __future__ import annotations

import base64
import io
import logging
import threading
import time
import uuid
from collections import OrderedDict
from datetime import UTC, datetime, timedelta, tzinfo

import numpy as np
from PIL import Image, ImageDraw

from .bus import Publisher
from .clips import ClipBuffer
from .config import Camera
from .detect import Detector
from .sources import frames
from .track import Track, Tracker
from .detect import Detection
from .prefilter import MotionPrefilter
from .reid import EARLY_AT, CropBook, Fingerprinter
from .zones import Zone, ended, excluded, gate

log = logging.getLogger(__name__)
HEALTH_EVERY_S = 5.0
CROP_PAD = 0.35      # context around the person for the VLM
CROP_MIN_PX = 160    # upscale small crops so the VLM sees something (it can't verify a 41 px person)
CROP_KEEP_S = 600    # enter crops wait here for the console (claim check); never stored, never on a stream
CROP_KEEP_N = 300


def crop_jpeg(rgb: np.ndarray, box: np.ndarray) -> bytes:
    h, w = rgb.shape[:2]
    x0, y0, x1, y1 = box
    px, py = (x1 - x0) * CROP_PAD, (y1 - y0) * CROP_PAD
    c = Image.fromarray(rgb[int(max(0, y0 - py)):int(min(h, y1 + py)), int(max(0, x0 - px)):int(min(w, x1 + px))])
    if c.height < CROP_MIN_PX:
        c = c.resize((max(1, int(c.width * CROP_MIN_PX / c.height)), CROP_MIN_PX), Image.LANCZOS)
    buf = io.BytesIO()
    c.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class CameraWorker(threading.Thread):
    def __init__(self, cam: Camera, fps: float, bus: Publisher, jpeg_quality: int,
                 detector: Detector | None, site_tz: tzinfo, prefilter: MotionPrefilter | None = None,
                 reid: Fingerprinter | None = None, clip_buffer_s: float = 0.0):
        super().__init__(name=cam.id, daemon=True)
        self.cam, self.fps, self.bus, self.q = cam, fps, bus, jpeg_quality
        self.detector, self.site_tz = detector, site_tz
        self.prefilter = prefilter  # None: every frame goes to the detector
        self.reid = reid if cam.links else None  # only cameras a person can walk between are fingerprinted
        self.crops = CropBook()
        self.clips = ClipBuffer(clip_buffer_s) if clip_buffer_s > 0 else None  # for alarm clips (clips.py)
        self.zones: list[Zone] = list(cam.zones)  # replaced whole when the console publishes new zones
        self.zones_version: int | str = "cameras.yaml"
        self._retired: list[Zone] = []           # zones removed while someone was alarmed in them
        self.tracker = Tracker(cam.id)
        self.jpeg: bytes | None = None
        self.frame_seq = 0
        self.last_frame_at: datetime | None = None
        self.size: tuple[int, int] | None = None
        self.new_frame = threading.Condition()
        self.live_tracks: list[dict] = []
        self.det_ms: float = 0.0
        self.det_errors = 0
        self.best_crops: dict[str, bytes] = {}
        self._enter_crops: OrderedDict[str, tuple[float, bytes]] = OrderedDict()  # track_id -> (at, jpeg)
        self._enter_lock = threading.Lock()
        self._fps_window: list[float] = []

    @property
    def measured_fps(self) -> float:
        w = self._fps_window
        return (len(w) - 1) / (w[-1] - w[0]) if len(w) > 1 and w[-1] > w[0] else 0.0

    def status(self) -> dict:
        age = (datetime.now(UTC) - self.last_frame_at).total_seconds() if self.last_frame_at else None
        return {
            "cam": self.cam.id, "name": self.cam.name, "mode": self.cam.mode,
            "state": "live" if age is not None and age < 3 else "stale" if age is not None else "connecting",
            "fps": round(self.measured_fps, 1), "frame_seq": self.frame_seq, "size": self.size,
            "last_frame_at": self.last_frame_at, "detector": self.detector is not None,
            "det_ms": round(self.det_ms, 1), "det_errors": self.det_errors, "tracks": len(self.live_tracks),
            "zones": [z.view() for z in self.zones], "zones_version": self.zones_version,
            "prefilter": self.prefilter.view() if self.prefilter else {"on": False},
            "links": [l.to for l in self.cam.links], "reid": self.reid is not None,
        }

    def _event(self, kind: str, t: Track, zone, captured_at: datetime, rgb: np.ndarray | None) -> dict:
        w, h = self.size
        ev = {
            "event_id": str(uuid.uuid4()), "event_type": kind, "cam_id": self.cam.id, "cam_name": self.cam.name,
            "mode": self.cam.mode, "track_id": t.track_id, "zone_id": zone.zone_id, "zone_name": zone.name,
            "zone_kind": zone.kind, "zone_version": zone.version, "policy_id": zone.policy.policy_id,
            "observed_at": captured_at, "published_at": datetime.now(UTC), "frame_seq": self.frame_seq,
            "box": [round(float(t.box[0]) / w, 4), round(float(t.box[1]) / h, 4),
                    round(float(t.box[2]) / w, 4), round(float(t.box[3]) / h, 4)],
            "box_h_px": round(t.height, 1), "score": round(t.score, 3),
            "dwell_s": round(t.last_seen - t.first_seen, 2),
        }
        if kind == "enter" and rgb is not None:
            # Claim check: the image stays here and the event says it exists. Crops on the 7-day streams filled
            # the broker (2026-10-29); the console fetches /cams/<cam>/crops/<track>.jpg when it raises the alarm.
            self._keep_crop(t.track_id, self.best_crops.get(t.track_id) or crop_jpeg(rgb, t.box))
            ev["crop"] = True
        return ev

    def _keep_crop(self, track_id: str, jpeg: bytes) -> None:
        now = time.monotonic()
        with self._enter_lock:
            self._enter_crops[track_id] = (now, jpeg)
            self._enter_crops.move_to_end(track_id)
            while self._enter_crops and (len(self._enter_crops) > CROP_KEEP_N
                                         or now - next(iter(self._enter_crops.values()))[0] > CROP_KEEP_S):
                self._enter_crops.popitem(last=False)

    def enter_crop(self, track_id: str) -> bytes | None:
        """The crop sent with a track's latest `enter`, while it is kept (CROP_KEEP_S)."""
        with self._enter_lock:
            hit = self._enter_crops.get(track_id)
        return hit[1] if hit and time.monotonic() - hit[0] <= CROP_KEEP_S else None

    def _track_summary(self, t: Track) -> dict:
        """Published once when a track ends: who was seen (not who they are), for how long, how big."""
        now_utc, now_mono = datetime.now(UTC), time.monotonic()
        at = lambda mono: now_utc - timedelta(seconds=now_mono - mono)
        return {
            "track_id": t.track_id, "cam_id": self.cam.id, "cam_name": self.cam.name, "mode": self.cam.mode,
            "first_seen": at(t.first_seen), "last_seen": at(t.last_seen), "max_box_h_px": round(t.best_h, 1),
            "hits": t.hits, "zones": [z for z, st in t.state.items() if st.get("ever")],
            "published_at": now_utc,
        }

    def _fingerprint(self, t: Track, kind: str) -> None:
        """Queue a fingerprint request: early (still in view) or final (track ended). No identity in it."""
        crops = self.crops.crops(t.track_id) if kind == "early" else self.crops.pop(t.track_id)
        if not crops:
            return
        s = self._track_summary(t)
        msg = {"track_id": t.track_id, "cam_id": self.cam.id, "cam_name": self.cam.name, "kind": kind,
               "first_seen": s["first_seen"], "last_seen": s["last_seen"], "ended": kind == "final",
               "links": [{"to": l.to, "min_s": l.min_s, "max_s": l.max_s} for l in self.cam.links],
               "published_at": s["published_at"]}
        if crop := self.best_crops.get(t.track_id):  # for the security officer's timeline; expires with it
            msg["crop_jpeg_b64"] = base64.b64encode(crop).decode()
        self.reid.submit(msg, crops)

    def apply_zones(self, zones: list[Zone], version: int | str) -> None:
        """New zones from the console. Alarms open in a zone that disappears are closed on the next frame."""
        keep = {z.zone_id for z in zones}
        self._retired = [z for z in self.zones if z.zone_id not in keep]
        self.zones, self.zones_version = zones, version
        log.info("%s: zones v%s applied (%d zones)", self.cam.id, version, len(zones))

    def _keep(self, d: Detection, zones: list[Zone]) -> bool:
        w, h = self.size
        return not excluded(zones, (d.x0 + d.x1) / 2 / w, min(d.y1 / h, 0.999))

    def _draw(self, rgb: np.ndarray, tracks: list[Track]) -> Image.Image:
        img = Image.fromarray(rgb)
        d = ImageDraw.Draw(img)  # zones are drawn by the console as a live overlay, not burned in
        for t in tracks:
            alarmed = any(s.get("alarmed") for s in t.state.values())
            col = (235, 80, 70) if alarmed else (90, 200, 140)
            d.rectangle(list(map(float, t.box)), outline=col, width=2)
            d.text((float(t.box[0]), float(t.box[1]) - 11), t.track_id.split("-")[-1], fill=col)
        return img

    def run(self) -> None:
        next_health = 0.0
        for captured_at, rgb in frames(self.cam.url, self.fps, self.cam.max_width, self.clips):
            now = time.monotonic()
            self.size = (rgb.shape[1], rgb.shape[0])
            live: list[Track] = []
            # The prefilter only decides whether to ask the detector; a skipped frame still reaches the wall.
            ask = self.detector is not None and (
                self.prefilter is None or self.prefilter.wants(rgb, self.zones, bool(self.tracker.tracks), now))
            if ask:
                try:
                    t0 = time.perf_counter()
                    dets = self.detector(rgb)
                    self.det_ms = 0.8 * self.det_ms + 0.2 * (time.perf_counter() - t0) * 1000
                    zones, local = self.zones, captured_at.astimezone(self.site_tz)
                    dets = [d for d in dets if self._keep(d, zones)]  # exclusion zones: never tracked
                    live, gone = self.tracker.update(dets, now)
                    if self._retired:
                        for t in self.tracker.tracks:
                            for kind, zone in ended(t, self._retired):
                                t.state[zone.zone_id]["alarmed"] = False
                                self.bus.publish(f"zone.{self.cam.id}", self._event(kind, t, zone, captured_at, None))
                        self._retired = []
                    for t in live:
                        # the tallest view so far; or the first confirmed view, since best_h also counts the
                        # frames before confirmation and the track would otherwise have no crop yet
                        if t.height >= t.best_h - 0.5 or t.track_id not in self.best_crops:
                            self.best_crops[t.track_id] = crop_jpeg(rgb, t.box)
                        if self.reid:
                            others = [o.box for o in live if o is not t]
                            n = self.crops.offer(t.track_id, t.box, others, rgb, now)
                            if n >= EARLY_AT and not self.crops.tracks[t.track_id].early_sent:
                                self.crops.tracks[t.track_id].early_sent = True
                                self._fingerprint(t, "early")
                        for kind, zone in gate(t, zones, self.size, now, local):
                            self.bus.publish(f"zone.{self.cam.id}", self._event(kind, t, zone, captured_at, rgb))
                    for t in gone:
                        for kind, zone in ended(t, zones):
                            self.bus.publish(f"zone.{self.cam.id}", self._event(kind, t, zone, captured_at, None))
                        self.bus.publish(f"track.{self.cam.id}", self._track_summary(t))
                        if self.reid:
                            self._fingerprint(t, "final")  # reads best_crops, so before the pop
                        self.best_crops.pop(t.track_id, None)
                except Exception as e:  # Triton down: keep the wall live, report it in health
                    self.det_errors += 1
                    if self.det_errors % 50 == 1:
                        log.warning("%s detector: %s", self.cam.id, e)
            self.live_tracks = [{"track_id": t.track_id, "box": [float(v) for v in t.box], "score": t.score,
                                 "alarmed": any(s.get("alarmed") for s in t.state.values())} for t in live]
            buf = io.BytesIO()
            self._draw(rgb, live).save(buf, "JPEG", quality=self.q)
            with self.new_frame:
                self.jpeg, self.last_frame_at, self.frame_seq = buf.getvalue(), captured_at, self.frame_seq + 1
                self.new_frame.notify_all()
            self._fps_window = [t for t in self._fps_window if now - t < 5] + [now]
            if now >= next_health:
                self.bus.publish(f"health.{self.cam.id}", self.status())
                next_health = now + HEALTH_EVERY_S
