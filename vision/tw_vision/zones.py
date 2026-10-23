"""Protected zones and the gate that turns tracks into zone events.

Geometry is in normalised [0,1] image coordinates (x right, y down) and is tested at the person's feet.
Kinds:
  area       alarm after the feet stay inside for the policy's dwell time; `exit` on leaving
  tripwire   alarm when the feet cross the line inward (the `direction` side); `exit` on crossing back
  exclusion  never alarms; detections whose feet fall inside are dropped before tracking
A zone carries its resolved policy: when it is armed, the dwell, and the minimum person size and
detector score that count. Zones come from the console (tw.config stream) or, until one arrives,
from cameras.yaml with the default policy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .track import Track

SIDE_EPS = 0.004  # normalised distance from a tripwire that counts as "on the line" (jitter band)


@dataclass(frozen=True)
class Policy:
    policy_id: str = "default"
    name: str = "Default"
    schedule: dict = field(default_factory=lambda: {"mode": "always"})
    dwell_s: float = 1.0
    min_height_px: float = 0.0
    min_score: float = 0.0

    def armed(self, local: datetime) -> bool:
        s = self.schedule or {}
        if s.get("mode", "always") == "always":
            return True
        days = s.get("days")
        if days is not None and local.weekday() not in days:
            return False
        hm = local.hour * 60 + local.minute
        start, end = (int(v[:2]) * 60 + int(v[3:5]) for v in (s.get("start", "00:00"), s.get("end", "00:00")))
        return start <= hm < end if start <= end else hm >= start or hm < end  # windows may cross midnight


@dataclass(frozen=True)
class Zone:
    zone_id: str
    name: str
    polygon: list[tuple[float, float]]  # area/exclusion: polygon; tripwire: [p1, p2]
    kind: str = "area"
    direction: int = 1                  # tripwire: +1 = the left of p1->p2 (as seen on screen) is inside
    policy: Policy = field(default_factory=Policy)
    version: int = 1

    def contains(self, x: float, y: float) -> bool:
        """Even-odd ray cast; x, y normalised."""
        inside, pts = False, self.polygon
        for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                inside = not inside
        return inside

    def side(self, x: float, y: float) -> int:
        """Tripwire: +1 inside, -1 outside, 0 within the jitter band of the line."""
        (x1, y1), (x2, y2) = self.polygon[:2]
        dx, dy = x2 - x1, y2 - y1
        cross = dx * (y - y1) - dy * (x - x1)  # image y points down: on-screen left of p1->p2 is cross < 0
        d = -cross / ((dx * dx + dy * dy) ** 0.5 or 1e-9) * self.direction
        return 0 if abs(d) < SIDE_EPS else (1 if d > 0 else -1)

    def crossed(self, a: tuple[float, float], b: tuple[float, float]) -> bool:
        """Does the foot path a->b cut the wire segment itself (not just its infinite line)?"""
        (x1, y1), (x2, y2) = self.polygon[:2]

        def orient(px, py, qx, qy, rx, ry):
            return (qx - px) * (ry - py) - (qy - py) * (rx - px)

        return ((orient(x1, y1, x2, y2, *a) > 0) != (orient(x1, y1, x2, y2, *b) > 0)
                and (orient(*a, *b, x1, y1) > 0) != (orient(*a, *b, x2, y2) > 0))

    def qualifies(self, t: Track) -> bool:
        return t.best_h >= self.policy.min_height_px and t.best_score >= self.policy.min_score

    def view(self) -> dict:
        p = self.policy
        return {"id": self.zone_id, "name": self.name, "kind": self.kind, "points": self.polygon,
                "polygon": self.polygon, "direction": self.direction, "version": self.version,
                "policy": {"id": p.policy_id, "name": p.name, "schedule": p.schedule, "dwell_s": p.dwell_s,
                           "min_height_px": p.min_height_px, "min_score": p.min_score}}


FULL_FRAME = Zone("z-all", "Whole view", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])


def excluded(zones: list[Zone], fx: float, fy: float) -> bool:
    return any(z.kind == "exclusion" and z.contains(fx, fy) for z in zones)


def gate(track: Track, zones: list[Zone], size: tuple[int, int], now: float, local: datetime) -> list[tuple[str, Zone]]:
    """Advance one track's per-zone state; return the events it raises this frame."""
    w, h = size
    fx, fy = track.foot[0] / w, min(track.foot[1] / h, 0.999)
    events = []
    for z in zones:
        if z.kind == "exclusion":
            continue
        st = track.state.setdefault(z.zone_id, {"since": None, "alarmed": False})
        live = z.policy.armed(local) and z.qualifies(track)
        if z.kind == "tripwire":
            side = z.side(fx, fy)
            prev, last = st.get("side"), st.get("foot")
            if side and prev and side != prev and last and z.crossed(last, (fx, fy)):
                if side > 0 and live and not st["alarmed"]:
                    st["alarmed"] = st["ever"] = True
                    events.append(("enter", z))
                elif side < 0 and st["alarmed"]:
                    st["alarmed"] = False
                    events.append(("exit", z))
            if side:
                st["side"], st["foot"] = side, (fx, fy)
            continue
        if live and z.contains(fx, fy):
            st["since"] = st["since"] or now
            if not st["alarmed"] and now - st["since"] >= z.policy.dwell_s:
                st["alarmed"] = st["ever"] = True
                events.append(("enter", z))
        else:
            if st["alarmed"]:
                events.append(("exit", z))
            st["since"], st["alarmed"] = None, False
    return events


def ended(track: Track, zones: list[Zone]) -> list[tuple[str, Zone]]:
    return [("exit", z) for z in zones if track.state.get(z.zone_id, {}).get("alarmed")]
