"""Zone events -> operator alarms. One open alarm per camera; people who enter while it is open join it.

This is the logic `tw-alarm` (SCDF, Java) will own once the stream is built, with GemFire as the
store. Until then it runs in the console process and lives in memory (lost on restart).

Lifecycle: NEW (raised on the first `enter`) -> ACKNOWLEDGED -> CLEARED, both operator actions.
A camera is "occupied" while any of its alarm's people are still inside a zone. Clearing closes the
alarm; the next `enter` on that camera raises a new one.
"""

from __future__ import annotations

import base64
import itertools
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

TRACK_TTL_S = 300  # an `exit` lost in transit (e.g. tw-vision restart) must not keep a camera lit forever


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


@dataclass
class Alarm:
    alarm_id: str
    cam_id: str
    cam_name: str
    mode: str
    raised_at: datetime          # observed_at of the first enter (camera time)
    received_at: datetime        # when the console got it: raised_at -> received_at is alarm latency
    state: str = "NEW"
    zones: dict[str, str] = field(default_factory=dict)          # zone_id -> name
    inside: dict[str, datetime] = field(default_factory=dict)    # track_id -> entered_at (still in zone)
    seen: set[str] = field(default_factory=set)
    last_activity: datetime | None = None
    crop: bytes | None = None    # first person's best crop (the VLM input)
    score: float = 0.0
    box_h_px: float = 0.0
    first_track: str = ""
    acked_at: str | None = None
    acked_by: str | None = None
    cleared_at: str | None = None
    audit: list[dict] = field(default_factory=list)

    @property
    def occupied(self) -> bool:
        return bool(self.inside)

    def view(self) -> dict:
        return {
            "alarm_id": self.alarm_id, "cam_id": self.cam_id, "cam_name": self.cam_name, "mode": self.mode,
            "state": self.state, "raised_at": self.raised_at.isoformat(),
            "latency_s": round((self.received_at - self.raised_at).total_seconds(), 2),
            "zones": list(self.zones.values()), "occupied": self.occupied, "inside": len(self.inside),
            "people": len(self.seen), "last_activity": self.last_activity.isoformat() if self.last_activity else None,
            "score": round(self.score, 2), "box_h_px": self.box_h_px, "has_crop": self.crop is not None,
            "audit": self.audit,
        }


class AlarmBook:
    def __init__(self, keep: int = 100, on_change: Callable[[str, dict], None] | None = None):
        """on_change(action, record) fires for raised / updated / acknowledged / cleared (for the record)."""
        self._on_change = on_change or (lambda *_: None)
        self._lock = threading.Lock()
        self._alarms: dict[str, Alarm] = {}
        self._open: dict[str, str] = {}  # cam_id -> alarm_id (not yet cleared)
        self._seq = itertools.count(1)
        self._keep = keep
        self.version = 0
        self.events_seen = 0

    def _bump(self) -> None:
        self.version += 1

    def _emit(self, action: str, a: Alarm, by: str = "system") -> None:
        v = a.view()
        v.pop("audit", None)
        self._on_change(action, {
            "audit_id": str(uuid.uuid4()), "action": action, "actor": by, "at": datetime.now(UTC).isoformat(),
            "alarm": {**v, "published_at": a.received_at.isoformat(), "zone_ids": list(a.zones),
                      "first_track": a.first_track, "acked_at": a.acked_at, "acked_by": a.acked_by,
                      "cleared_at": a.cleared_at},
        })

    def on_event(self, ev: dict) -> None:
        now = datetime.now(UTC)
        with self._lock:
            self.events_seen += 1
            cam, track = ev["cam_id"], ev["track_id"]
            a = self._alarms.get(self._open.get(cam, ""))
            if ev["event_type"] == "enter":
                if a is None:
                    a = Alarm(f"A-{now:%y%m%d-%H%M%S}-{next(self._seq):03d}", cam, ev["cam_name"], ev["mode"],
                              raised_at=_ts(ev["observed_at"]), received_at=now, first_track=track)
                    a.audit.append({"at": now.isoformat(), "action": "RAISED", "by": "system",
                                    "note": f"person in {ev['zone_name']}"})
                    self._alarms[a.alarm_id], self._open[cam] = a, a.alarm_id
                    self._trim()
                    raised = True
                else:
                    raised = False
                a.zones[ev["zone_id"]] = ev["zone_name"]
                a.inside[track] = now
                a.last_activity = now
                if ev.get("crop_jpeg_b64") and (a.crop is None or ev["score"] > a.score):
                    a.crop, a.score, a.box_h_px = base64.b64decode(ev["crop_jpeg_b64"]), ev["score"], ev["box_h_px"]
                joined = track not in a.seen
                a.seen.add(track)
                if raised or joined:
                    self._emit("raised" if raised else "updated", a)
                self._bump()
            elif ev["event_type"] == "exit" and a is not None and track in a.inside:
                del a.inside[track]
                a.last_activity = now
                self._bump()

    def expire(self) -> None:
        now = datetime.now(UTC)
        with self._lock:
            for aid in self._open.values():
                a = self._alarms[aid]
                stale = [t for t, at in a.inside.items() if (now - at).total_seconds() > TRACK_TTL_S]
                for t in stale:
                    del a.inside[t]
                if stale:
                    self._bump()

    def act(self, alarm_id: str, action: str, by: str = "operator") -> dict:
        with self._lock:
            a = self._alarms.get(alarm_id)
            if a is None:
                raise KeyError(alarm_id)
            now = datetime.now(UTC).isoformat()
            if action == "ack" and a.state == "NEW":
                a.state, a.acked_at, a.acked_by = "ACKNOWLEDGED", now, by
                a.audit.append({"at": now, "action": "ACKNOWLEDGED", "by": by})
                self._emit("acknowledged", a, by)
            elif action == "clear" and a.state != "CLEARED":
                a.state, a.cleared_at = "CLEARED", now
                a.inside.clear()
                a.audit.append({"at": now, "action": "CLEARED", "by": by})
                self._emit("cleared", a, by)
                if self._open.get(a.cam_id) == alarm_id:
                    del self._open[a.cam_id]
            else:
                raise ValueError(f"cannot {action} an alarm in state {a.state}")
            self._bump()
            return a.view()

    def crop(self, alarm_id: str) -> bytes | None:
        a = self._alarms.get(alarm_id)
        return a.crop if a else None

    def _trim(self) -> None:
        closed = [k for k, a in self._alarms.items() if a.state == "CLEARED"]
        for k in closed[: max(0, len(self._alarms) - self._keep)]:
            del self._alarms[k]

    def snapshot(self) -> dict:
        with self._lock:
            alarms = sorted(self._alarms.values(), key=lambda a: a.raised_at, reverse=True)
            return {
                "version": self.version,
                "alarms": [a.view() for a in alarms],
                "occupied": {a.cam_id: a.alarm_id for a in alarms if a.state != "CLEARED" and a.occupied},
                "events_seen": self.events_seen,
            }
