"""Protected zones and the persistence gate.

A zone is a polygon in normalised [0,1] image coordinates. A track raises `enter` only after its
feet have been inside the zone for `dwell_s` (default 1 s): the first false-alarm filter, before
any VLM. It raises `exit` when it leaves the zone or the track ends.
"""

from __future__ import annotations

from dataclasses import dataclass

from .track import Track


@dataclass(frozen=True)
class Zone:
    zone_id: str
    name: str
    polygon: list[tuple[float, float]]  # normalised

    def contains(self, x: float, y: float) -> bool:
        """Even-odd ray cast; x, y normalised."""
        inside, pts = False, self.polygon
        for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                inside = not inside
        return inside


FULL_FRAME = Zone("z-all", "Whole view", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])


def gate(track: Track, zones: list[Zone], size: tuple[int, int], now: float, dwell_s: float) -> list[tuple[str, Zone]]:
    """Advance one track's per-zone state; return the events it raises this frame."""
    w, h = size
    fx, fy = track.foot
    events = []
    for z in zones:
        st = track.state.setdefault(z.zone_id, {"since": None, "alarmed": False})
        if z.contains(fx / w, min(fy / h, 0.999)):
            st["since"] = st["since"] or now
            if not st["alarmed"] and now - st["since"] >= dwell_s:
                st["alarmed"] = st["ever"] = True
                events.append(("enter", z))
        else:
            if st["alarmed"]:
                events.append(("exit", z))
            st["since"], st["alarmed"] = None, False
    return events


def ended(track: Track, zones: list[Zone]) -> list[tuple[str, Zone]]:
    return [("exit", z) for z in zones if track.state.get(z.zone_id, {}).get("alarmed")]
