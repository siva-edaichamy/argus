"""Zones and zone policies: stored and audited in Greenplum, published to ag-vision over RabbitMQ.

A zone is per camera (its shape only makes sense in that camera's picture). A policy is shared: when
zones are armed and what counts as an intrusion. Editing a policy changes every zone that uses it, on
every camera; "apply to cameras" points every zone on the chosen cameras at one policy.
Every change writes an append-only audit row and republishes the whole configuration (config.zones),
which ag-vision applies live and reads back on restart.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from .db import pool

KINDS = ("area", "tripwire", "exclusion")
SEED_POLICIES = [
    {"policy_id": "p-perimeter", "name": "Perimeter · 24/7", "schedule": {"mode": "always"}, "dwell_s": 1.0,
     "min_height_px": 0, "min_score": 0},
    {"policy_id": "p-after-hours", "name": "After hours · 18:00–06:00",
     "schedule": {"mode": "window", "start": "18:00", "end": "06:00", "days": [0, 1, 2, 3, 4, 5, 6]},
     "dwell_s": 1.0, "min_height_px": 0, "min_score": 0},
]


class Invalid(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _j(v) -> str:
    return json.dumps(v, default=str)


def _validate_points(kind: str, pts) -> list[list[float]]:
    try:
        pts = [[round(float(x), 4), round(float(y), 4)] for x, y in pts]
    except (TypeError, ValueError):
        raise Invalid("points must be [[x, y], ...]")
    if any(not (0 <= v <= 1) for p in pts for v in p):
        raise Invalid("points must be inside the picture (0..1)")
    if kind == "tripwire" and len(pts) != 2:
        raise Invalid("a tripwire is exactly two points")
    if kind != "tripwire" and len(pts) < 3:
        raise Invalid("an area needs at least three points")
    return pts


def _validate_schedule(s: dict) -> dict:
    if (s or {}).get("mode", "always") == "always":
        return {"mode": "always"}
    hm = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
    if not (hm.match(str(s.get("start", ""))) and hm.match(str(s.get("end", "")))):
        raise Invalid("schedule times must be HH:MM")
    days = sorted({int(d) for d in s.get("days", range(7)) if 0 <= int(d) <= 6})
    if not days:
        raise Invalid("pick at least one day")
    return {"mode": "window", "start": s["start"], "end": s["end"], "days": days}


class ZoneStore:
    def __init__(self, publish: Callable[[dict], None]):
        self._publish = publish
        self._lock = threading.Lock()

    # ---------- reads ----------
    def policies(self) -> list[dict]:
        return [{**r, "updated_at": r["updated_at"].isoformat()} for r in pool.rows(
            "SELECT policy_id, name, schedule, dwell_s, min_height_px, min_score, updated_at, updated_by "
            "FROM ag_silver.zone_policy WHERE NOT retired ORDER BY name")]

    def zones(self, cam_id: str | None = None) -> list[dict]:
        rows = pool.rows(
            "SELECT cam_id, zone_id, name, kind, points, direction, policy_id, enabled, version, updated_at, updated_by "
            "FROM ag_silver.zone WHERE NOT retired " + ("AND cam_id = :cam " if cam_id else "") +
            "ORDER BY cam_id, zone_id", **({"cam": cam_id} if cam_id else {}))
        return [{**r, "updated_at": r["updated_at"].isoformat()} for r in rows]

    def audit(self, limit: int = 30) -> list[dict]:
        return [{**r, "at": r["at"].isoformat()} for r in pool.rows(
            "SELECT entity, entity_id, action, actor, at, after FROM ag_silver.zone_audit "
            "ORDER BY at DESC LIMIT :n::int", n=limit)]

    def version(self) -> int:
        """Config version = newest change, in epoch ms: increases with every edit, comparable across restarts."""
        r = pool.rows("SELECT greatest((SELECT max(updated_at) FROM ag_silver.zone), "
                      "(SELECT max(updated_at) FROM ag_silver.zone_policy)) AS t")[0]["t"]
        return int(r.timestamp() * 1000) if r else 0

    def config(self) -> dict:
        """What ag-vision runs: enabled zones per camera, each with its policy resolved."""
        pol = {p["policy_id"]: p for p in self.policies()}
        cams: dict[str, list] = {}
        for z in self.zones():
            cams.setdefault(z["cam_id"], [])
            if not z["enabled"]:
                continue
            p = pol.get(z["policy_id"]) if z["kind"] != "exclusion" else None
            cams[z["cam_id"]].append({k: z[k] for k in ("zone_id", "name", "kind", "points", "direction", "version")}
                                     | {"policy": {k: p[k] for k in ("policy_id", "name", "schedule", "dwell_s",
                                                                       "min_height_px", "min_score")} if p else None})
        return {"version": self.version(), "published_at": _now().isoformat(), "cameras": cams}

    def publish(self) -> dict:
        cfg = self.config()
        self._publish(cfg)
        return cfg

    # ---------- writes ----------
    def _audit(self, c, entity: str, entity_id: str, action: str, actor: str, before, after) -> None:
        c.run("INSERT INTO ag_silver.zone_audit (audit_id, entity, entity_id, action, actor, at, before, after) "
              "VALUES (:a, :e, :i, :act, :actor, now(), :b::jsonb, :af::jsonb)",
              a=str(uuid.uuid4()), e=entity, i=entity_id, act=action, actor=actor,
              b=_j(before) if before is not None else None, af=_j(after) if after is not None else None)

    def seed(self, vision_cams: list[dict], actor: str = "system") -> bool:
        """Policies on first run; then any camera with no stored zones (first run, or a camera added to
        cameras.yaml later) gets its cameras.yaml zones as area zones on the 24/7 policy."""
        seeded = False
        with self._lock, pool.tx() as c:
            if not c.run("SELECT count(*) FROM ag_silver.zone_policy")[0][0]:
                for p in SEED_POLICIES:
                    c.run("INSERT INTO ag_silver.zone_policy (policy_id, name, schedule, dwell_s, min_height_px, min_score, "
                          "updated_at, updated_by) VALUES (:id, :n, :s::jsonb, :d, :h, :sc, now(), :u)",
                          id=p["policy_id"], n=p["name"], s=_j(p["schedule"]), d=p["dwell_s"], h=p["min_height_px"],
                          sc=p["min_score"], u=actor)
                    self._audit(c, "policy", p["policy_id"], "created", actor, None, p)
                seeded = True
            known = {r[0] for r in c.run("SELECT DISTINCT cam_id FROM ag_silver.zone")}
            for cam in vision_cams:
                if cam["cam"] in known:
                    continue
                for z in cam.get("zones", []):
                    if z["id"] == "z-all":
                        continue
                    row = {"cam_id": cam["cam"], "zone_id": z["id"], "name": z["name"], "kind": "area",
                           "points": z.get("points") or z["polygon"], "policy_id": "p-perimeter"}
                    c.run("INSERT INTO ag_silver.zone (cam_id, zone_id, name, kind, points, direction, policy_id, "
                          "updated_at, updated_by) VALUES (:c, :z, :n, 'area', :p::jsonb, 1, 'p-perimeter', now(), :u)",
                          c=row["cam_id"], z=row["zone_id"], n=row["name"], p=_j(row["points"]), u=actor)
                    self._audit(c, "zone", f"{row['cam_id']}/{row['zone_id']}", "created", actor, None, row)
                    seeded = True
        return seeded

    def save_zone(self, body: dict, actor: str, cam_id: str, zone_id: str | None = None) -> dict:
        kind = body.get("kind", "area")
        if kind not in KINDS:
            raise Invalid(f"kind must be one of {', '.join(KINDS)}")
        name = str(body.get("name", "")).strip()[:60]
        if not name:
            raise Invalid("give the zone a name")
        pts = _validate_points(kind, body.get("points"))
        direction = -1 if int(body.get("direction", 1)) < 0 else 1
        policy_id = None if kind == "exclusion" else body.get("policy_id")
        enabled = bool(body.get("enabled", True))
        with self._lock, pool.tx() as c:
            if policy_id and not c.run("SELECT 1 FROM ag_silver.zone_policy WHERE policy_id = :p AND NOT retired",
                                       p=policy_id):
                raise Invalid("unknown policy")
            if kind != "exclusion" and not policy_id:
                raise Invalid("pick a policy")
            before = None
            if zone_id:
                old = c.run("SELECT name, kind, points, direction, policy_id, enabled, version FROM ag_silver.zone "
                            "WHERE cam_id = :c AND zone_id = :z AND NOT retired", c=cam_id, z=zone_id)
                if not old:
                    raise KeyError(zone_id)
                before = dict(zip(["name", "kind", "points", "direction", "policy_id", "enabled", "version"], old[0]))
                c.run("UPDATE ag_silver.zone SET name = :n, kind = :k, points = :p::jsonb, direction = :d, "
                      "policy_id = :pol, enabled = :e, version = version + 1, updated_at = now(), updated_by = :u "
                      "WHERE cam_id = :c AND zone_id = :z",
                      n=name, k=kind, p=_j(pts), d=direction, pol=policy_id, e=enabled, u=actor, c=cam_id, z=zone_id)
                action = "updated"
            else:
                used = {r[0] for r in c.run("SELECT zone_id FROM ag_silver.zone WHERE cam_id = :c", c=cam_id)}
                zone_id = next(f"z{i}" for i in range(1, 1000) if f"z{i}" not in used)  # never reuse a retired id
                c.run("INSERT INTO ag_silver.zone (cam_id, zone_id, name, kind, points, direction, policy_id, enabled, "
                      "updated_at, updated_by) VALUES (:c, :z, :n, :k, :p::jsonb, :d, :pol, :e, now(), :u)",
                      c=cam_id, z=zone_id, n=name, k=kind, p=_j(pts), d=direction, pol=policy_id, e=enabled, u=actor)
                action = "created"
            after = {"name": name, "kind": kind, "points": pts, "direction": direction, "policy_id": policy_id,
                     "enabled": enabled}
            self._audit(c, "zone", f"{cam_id}/{zone_id}", action, actor, before, after)
        self.publish()
        return {"cam_id": cam_id, "zone_id": zone_id, **after}

    def retire_zone(self, cam_id: str, zone_id: str, actor: str) -> None:
        with self._lock, pool.tx() as c:
            old = c.run("SELECT name, kind, points FROM ag_silver.zone WHERE cam_id = :c AND zone_id = :z AND NOT retired",
                        c=cam_id, z=zone_id)
            if not old:
                raise KeyError(zone_id)
            c.run("UPDATE ag_silver.zone SET retired = true, updated_at = now(), updated_by = :u "
                  "WHERE cam_id = :c AND zone_id = :z", u=actor, c=cam_id, z=zone_id)
            self._audit(c, "zone", f"{cam_id}/{zone_id}", "retired", actor,
                        dict(zip(["name", "kind", "points"], old[0])), None)
        self.publish()

    def save_policy(self, body: dict, actor: str, policy_id: str | None = None) -> dict:
        name = str(body.get("name", "")).strip()[:60]
        if not name:
            raise Invalid("give the policy a name")
        sched = _validate_schedule(body.get("schedule") or {})
        try:
            dwell = min(max(float(body.get("dwell_s", 1.0)), 0.0), 60.0)
            min_h = min(max(float(body.get("min_height_px", 0)), 0.0), 480.0)
            min_s = min(max(float(body.get("min_score", 0)), 0.0), 1.0)
        except (TypeError, ValueError):
            raise Invalid("dwell, size and confidence must be numbers")
        after = {"name": name, "schedule": sched, "dwell_s": dwell, "min_height_px": min_h, "min_score": min_s}
        with self._lock, pool.tx() as c:
            if policy_id:
                old = c.run("SELECT name, schedule, dwell_s, min_height_px, min_score FROM ag_silver.zone_policy "
                            "WHERE policy_id = :p AND NOT retired", p=policy_id)
                if not old:
                    raise KeyError(policy_id)
                c.run("UPDATE ag_silver.zone_policy SET name = :n, schedule = :s::jsonb, dwell_s = :d, "
                      "min_height_px = :h, min_score = :sc, updated_at = now(), updated_by = :u WHERE policy_id = :p",
                      n=name, s=_j(sched), d=dwell, h=min_h, sc=min_s, u=actor, p=policy_id)
                self._audit(c, "policy", policy_id, "updated", actor,
                            dict(zip(["name", "schedule", "dwell_s", "min_height_px", "min_score"], old[0])), after)
            else:
                policy_id = "p-" + uuid.uuid4().hex[:8]
                c.run("INSERT INTO ag_silver.zone_policy (policy_id, name, schedule, dwell_s, min_height_px, min_score, "
                      "updated_at, updated_by) VALUES (:p, :n, :s::jsonb, :d, :h, :sc, now(), :u)",
                      p=policy_id, n=name, s=_j(sched), d=dwell, h=min_h, sc=min_s, u=actor)
                self._audit(c, "policy", policy_id, "created", actor, None, after)
        self.publish()
        return {"policy_id": policy_id, **after}

    def apply_policy(self, policy_id: str, cam_ids: list[str], actor: str) -> int:
        """Point every area and tripwire zone on these cameras at one policy."""
        if not cam_ids:
            raise Invalid("pick at least one camera")
        with self._lock, pool.tx() as c:
            if not c.run("SELECT 1 FROM ag_silver.zone_policy WHERE policy_id = :p AND NOT retired", p=policy_id):
                raise KeyError(policy_id)
            n = 0
            for cam in cam_ids:
                hit = c.run("SELECT zone_id FROM ag_silver.zone WHERE cam_id = :c AND kind <> 'exclusion' "
                            "AND NOT retired AND policy_id IS DISTINCT FROM :p", c=cam, p=policy_id)
                if hit:
                    c.run("UPDATE ag_silver.zone SET policy_id = :p, version = version + 1, updated_at = now(), "
                          "updated_by = :u WHERE cam_id = :c AND kind <> 'exclusion' AND NOT retired "
                          "AND policy_id IS DISTINCT FROM :p", p=policy_id, u=actor, c=cam)
                    n += len(hit)
            self._audit(c, "policy", policy_id, "applied", actor, None, {"cameras": cam_ids, "zones_changed": n})
        self.publish()
        return n
