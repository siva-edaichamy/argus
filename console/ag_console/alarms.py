"""Zone events -> operator alarms. One open alarm per camera; people who enter while it is open join it.

It runs in the site console and lives in memory. On a restart the console rebuilds it from the site's own
ag.alarm-events stream (restore), so an open alarm survives with or without the hub.

Lifecycle: NEW (raised on the first `enter`) -> ACKNOWLEDGED -> CLEARED, both operator actions.
A camera is "occupied" while any of its alarm's people are still inside a zone. Clearing closes the
alarm; the next `enter` on that camera raises a new one.

Incidents: when the follower links a person who left one camera to an arrival on a linked camera
(follow.py), the alarm they were in gains a trail step ("possibly seen next on ..."), and an alarm the
arrival raises joins the same incident. Clearing an alarm tells the follower to forget its people.
"""

from __future__ import annotations

import base64
import itertools
import os
import queue
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

SITE_ID = os.environ.get("AG_SITE_ID", "")
LINKS_KEEP = 500  # handoffs remembered for arrivals that enter a zone later
TRACK_TTL_S = 300  # an `exit` lost in transit (e.g. ag-vision restart) must not keep a camera lit forever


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
    crop_ref: tuple[str, str] | None = None  # (cam, track) whose crop ag-vision holds, not fetched yet
    score: float = 0.0
    box_h_px: float = 0.0
    first_track: str = ""
    acked_at: str | None = None
    acked_by: str | None = None
    cleared_at: str | None = None
    audit: list[dict] = field(default_factory=list)
    incident_id: str = ""        # shared by alarms the follower linked; defaults to the alarm's own id
    trail: list[dict] = field(default_factory=list)              # handoff steps, oldest first
    trail_crops: dict[str, bytes] = field(default_factory=dict)  # handoff_id -> the other camera's crop
    triage: dict | None = None   # advisory priority from triage.py; never changes the alarm's state
    clip: dict | None = None     # the stored clip's size, hash and window (clips.py); the video is on HDFS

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
            "score": round(self.score, 2), "box_h_px": self.box_h_px, "has_crop": self.crop is not None or self.crop_ref is not None,
            "audit": self.audit, "incident_id": self.incident_id or self.alarm_id, "trail": self.trail,
            "triage": self.triage, "clip": self.clip,
        }


class AlarmBook:
    def __init__(self, keep: int = 100, on_change: Callable[[str, dict], None] | None = None,
                 on_close: Callable[[set[str]], None] | None = None,
                 fetch_crop: Callable[[str, str], bytes | None] | None = None):
        """on_change(action, record) fires for raised / updated / followed / acknowledged / cleared (for the
        record); on_close(track_ids) fires when an alarm is cleared. fetch_crop(cam, track) gets an enter's
        crop from ag-vision (events carry only a flag); it runs on its own thread, never on the alarm path."""
        self._fetch_crop = fetch_crop
        self._crop_q: queue.Queue[str] = queue.Queue()
        if fetch_crop:
            threading.Thread(target=self._crops, name="alarm-crops", daemon=True).start()
        self._on_change = on_change or (lambda *_: None)
        self._on_close = on_close or (lambda _: None)
        self._links: dict[str, object] = {}  # to_track -> Handoff, for arrivals not yet in an alarm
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
                      "cleared_at": a.cleared_at, "incident_id": a.incident_id or a.alarm_id},
        })

    def on_event(self, ev: dict) -> None:
        now = datetime.now(UTC)
        with self._lock:
            self.events_seen += 1
            cam, track = ev["cam_id"], ev["track_id"]
            a = self._alarms.get(self._open.get(cam, ""))
            if ev["event_type"] == "enter":
                if a is None:
                    site = f"{SITE_ID}-" if SITE_ID else ""  # two sites must never mint the same alarm id
                    a = Alarm(f"A-{site}{now:%y%m%d-%H%M%S}-{next(self._seq):03d}", cam, ev["cam_name"], ev["mode"],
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
                better = (a.crop is None and a.crop_ref is None) or ev["score"] > a.score
                if ev.get("crop_jpeg_b64") and better:  # events from before crops stayed in ag-vision
                    a.crop, a.crop_ref = base64.b64decode(ev["crop_jpeg_b64"]), None
                    a.score, a.box_h_px = ev["score"], ev["box_h_px"]
                elif ev.get("crop") and better:
                    a.crop_ref, a.score, a.box_h_px = (cam, track), ev["score"], ev["box_h_px"]
                    self._crop_q.put(a.alarm_id)
                joined = track not in a.seen
                a.seen.add(track)
                if raised or joined:
                    self._emit("raised" if raised else "updated", a)
                    if (h := self._links.get(track)) is not None:  # this arrival was linked before entering
                        self._apply(h)
                self._bump()
            elif ev["event_type"] == "exit" and a is not None and track in a.inside:
                del a.inside[track]
                a.last_activity = now
                self._bump()

    def _holding(self, track: str) -> Alarm | None:
        """The open alarm this person is part of, if any."""
        for aid in self._open.values():
            if track in self._alarms[aid].seen:
                return self._alarms[aid]
        return None

    def follow(self, h) -> None:
        """A handoff from the follower (follow.Handoff)."""
        with self._lock:
            self._links[h.to_track] = h
            while len(self._links) > LINKS_KEEP:
                del self._links[next(iter(self._links))]
            self._apply(h)
            self._bump()

    def _apply(self, h) -> None:
        """Put a handoff on the alarms it touches. Idempotent: each alarm records each handoff once."""
        frm, to = self._holding(h.from_track), self._holding(h.to_track)
        step = {"handoff_id": h.handoff_id, "from_cam": h.from_cam, "from_cam_name": h.from_cam_name,
                "to_cam": h.to_cam, "to_cam_name": h.to_cam_name, "left_at": h.left_at.isoformat(),
                "arrived_at": h.arrived_at.isoformat(), "walk_s": round(h.walk_s, 1),
                "similarity": round(h.similarity, 2)}
        now = datetime.now(UTC).isoformat()
        if frm is not None and all(s["handoff_id"] != h.handoff_id for s in frm.trail):
            frm.trail.append({**step, "dir": "next", "alarm_id": to.alarm_id if to else None})
            if h.to_crop:
                frm.trail_crops[h.handoff_id] = h.to_crop
            frm.audit.append({"at": now, "action": "FOLLOWED", "by": "system",
                              "note": f"possibly seen next on {h.to_cam_name} (match {h.similarity:.2f})"})
            self._emit("followed", frm)
        if to is not None and all(s["handoff_id"] != h.handoff_id for s in to.trail):
            to.trail.insert(0, {**step, "dir": "from", "alarm_id": frm.alarm_id if frm else None})
            if h.from_crop:
                to.trail_crops[h.handoff_id] = h.from_crop
            if frm is not None:
                to.incident_id = frm.incident_id or frm.alarm_id
                for s in frm.trail:  # the earlier step now names the alarm it led to
                    if s["handoff_id"] == h.handoff_id:
                        s["alarm_id"] = to.alarm_id
            to.audit.append({"at": now, "action": "FOLLOWED", "by": "system",
                             "note": f"possibly arrived from {h.from_cam_name} (match {h.similarity:.2f})"})
            self._emit("followed", to)

    def trail_crop(self, alarm_id: str, handoff_id: str) -> bytes | None:
        a = self._alarms.get(alarm_id)
        return a.trail_crops.get(handoff_id) if a else None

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
                self._on_close(set(a.seen))  # the incident is closed here: its fingerprints go
                a.trail_crops.clear()
            else:
                raise ValueError(f"cannot {action} an alarm in state {a.state}")
            self._bump()
            return a.view()

    # ---------- triage (advisory; see triage.py) ----------
    def triage_input(self, alarm_id: str) -> dict | None:
        """A consistent copy of what triage may look at: where, when and how long, never who."""
        self.crop(alarm_id)  # the look needs the crop: fetch it if it hasn't arrived
        with self._lock:
            a = self._alarms.get(alarm_id)
            if a is None:
                return None
            return {"alarm_id": a.alarm_id, "cam_id": a.cam_id, "cam_name": a.cam_name, "mode": a.mode,
                    "state": a.state, "raised_at": a.raised_at, "zones": dict(a.zones),
                    "inside_since": list(a.inside.values()), "entries": len(a.seen),
                    "trail": [dict(s) for s in a.trail], "crop": a.crop, "triage": dict(a.triage or {})}

    def set_triage(self, alarm_id: str, t: dict, emit: bool = True) -> None:
        with self._lock:
            a = self._alarms.get(alarm_id)
            if a is None:
                return
            a.triage = t
            if emit and t.get("status") == "done":
                note = f"{t['priority']}" + (f" (was {t['prior']})" if t.get("prior") and t["prior"] != t["priority"] else "")
                a.audit.append({"at": t["at"], "action": "TRIAGED", "by": "argus-triage", "note": note})
                self._emit("triaged", a, "argus-triage")
            self._bump()

    def triage_verdict(self, alarm_id: str, verdict: str, by: str) -> dict:
        """The officer agrees or disagrees with the triage: the record that measures it."""
        if verdict not in ("agree", "disagree"):
            raise ValueError(f"unknown verdict {verdict}")
        with self._lock:
            a = self._alarms.get(alarm_id)
            if a is None:
                raise KeyError(alarm_id)
            if not a.triage or a.triage.get("status") != "done":
                raise ValueError("no triage to judge yet")
            now = datetime.now(UTC).isoformat()
            a.triage = {**a.triage, "verdict": verdict, "verdict_by": by, "verdict_at": now}
            a.audit.append({"at": now, "action": "TRIAGE " + verdict.upper() + "D", "by": by,
                            "note": a.triage["priority"]})
            self._emit("triage_verdict", a, by)
            self._bump()
            return a.view()

    def set_clip(self, alarm_id: str, info: dict) -> None:
        """A clip of this alarm is in the data lake: the record says so, with its size and hash."""
        with self._lock:
            a = self._alarms.get(alarm_id)
            if a is None:
                return
            a.clip = info
            a.audit.append({"at": info["stored_at"], "action": "CLIP STORED", "by": "argus-clips",
                            "note": f"{info['seconds']} s"})
            self._emit("clip_stored", a, "argus-clips")
            self._bump()

    def crop(self, alarm_id: str) -> bytes | None:
        """The alarm's best crop, fetched from ag-vision now if the background fetch hasn't got it yet."""
        with self._lock:
            a = self._alarms.get(alarm_id)
            if a is None:
                return None
            if a.crop_ref is None or not self._fetch_crop:
                return a.crop
            ref = a.crop_ref
        jpg = self._fetch_crop(*ref)
        with self._lock:
            if jpg and a.crop_ref == ref:  # a better view may have arrived meanwhile
                a.crop, a.crop_ref = jpg, None
                self._bump()
            elif a.crop_ref == ref and a.crop is not None:
                a.crop_ref = None  # expired at ag-vision: keep the earlier crop
            return a.crop

    def _crops(self) -> None:
        while True:
            self.crop(self._crop_q.get())

    def restore(self, records: list[dict]) -> list[str]:
        """Rebuild alarms from the site's own ag.alarm-events after a restart (oldest record first), so an open
        alarm survives the console even with the hub out of reach. Each alarm takes its latest record; the audit
        is rebuilt from the actions. Who is inside now is not restored: the next enter lights the camera again.
        Returns the ids of the open alarms restored. Emits nothing: these are already on the record."""
        latest: dict[str, dict] = {}
        audits: dict[str, list[dict]] = {}
        for r in records:
            al = r.get("alarm") or {}
            aid = al.get("alarm_id")
            if not aid or (SITE_ID and r.get("site_id") not in (None, SITE_ID)):
                continue
            latest[aid] = r
            act = r.get("action", "")
            if act == "updated":
                continue
            note = {"raised": "person in " + ", ".join(al.get("zones") or []),
                    "triaged": (al.get("triage") or {}).get("priority"),
                    "triage_verdict": (al.get("triage") or {}).get("priority")}.get(act)
            label = {"triage_verdict": "TRIAGE " + str((al.get("triage") or {}).get("verdict", "")).upper() + "D",
                     "clip_stored": "CLIP STORED"}.get(act, act.upper())
            audits.setdefault(aid, []).append({"at": r.get("at"), "action": label, "by": r.get("actor", "system")}
                                              | ({"note": note} if note else {}))
        now = datetime.now(UTC)
        opened: list[str] = []
        with self._lock:
            for aid, r in sorted(latest.items(), key=lambda kv: kv[1]["alarm"]["raised_at"]):
                if aid in self._alarms:
                    continue
                al = r["alarm"]
                raised = _ts(al["raised_at"])
                a = Alarm(aid, al["cam_id"], al.get("cam_name") or al["cam_id"], al.get("mode") or "",
                          raised_at=raised, received_at=_ts(al["published_at"]) if al.get("published_at") else raised,
                          state=al.get("state") or "NEW", zones=dict(zip(al.get("zone_ids") or [], al.get("zones") or [])),
                          seen={al["first_track"]} if al.get("first_track") else set(), score=al.get("score") or 0.0,
                          box_h_px=al.get("box_h_px") or 0.0, first_track=al.get("first_track") or "",
                          acked_at=al.get("acked_at"), acked_by=al.get("acked_by"), cleared_at=al.get("cleared_at"),
                          audit=audits.get(aid, []), incident_id=al.get("incident_id") or "",
                          trail=al.get("trail") or [], triage=al.get("triage"), clip=al.get("clip"))
                a.last_activity = _ts(al["last_activity"]) if al.get("last_activity") else raised
                if a.state != "CLEARED":
                    a.audit.append({"at": now.isoformat(), "action": "RESTORED", "by": "system",
                                    "note": "the console restarted; rebuilt from the site's event stream"})
                    if a.first_track and self._fetch_crop:
                        a.crop_ref = (a.cam_id, a.first_track)  # ag-vision may still hold it (10 min)
                        self._crop_q.put(aid)
                    self._open[a.cam_id] = aid  # raised in order, so the newest open alarm per camera wins
                    opened.append(aid)
                self._alarms[aid] = a
            self._trim()
            self._bump()
        return opened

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
