"""Activity queries over Greenplum, shared by the dashboard API and the Ask agent's tools.

Windows are relative to ag_silver.ref_ts() (newest recorded event), never now(): replayed or
dated footage must still read correctly. Every function is read-only and returns plain JSON.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .db import pool

WIN = "r.ref - make_interval(mins => :minutes::int)"
REF = "WITH r AS (SELECT ag_silver.ref_ts() AS ref)"


def bucket_for(minutes: int) -> int:
    return 300 if minutes <= 60 else 900 if minutes <= 360 else 3600 if minutes <= 1440 else 21600


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _clean(rows: list[dict]) -> list[dict]:
    return [{k: (round(v, 2) if isinstance(v, float) else _iso(v)) for k, v in r.items()} for r in rows]


def _cam(cam_id: str | None) -> str:
    return "AND cam_id = :cam" if cam_id else ""


def window(minutes: int) -> dict:
    r = pool.rows(f"{REF} SELECT {WIN} AS since, r.ref AS until FROM r", minutes=minutes)[0]
    cov = pool.rows("SELECT min(first_seen) AS t FROM ag_silver.track")[0]["t"]
    return {"minutes": minutes, "since": _iso(r["since"]), "until": _iso(r["until"]),
            # people-seen counts only exist from when track summaries started being recorded
            "people_seen_recorded_since": _iso(cov)}


def summary(minutes: int = 60, cam_id: str | None = None) -> dict:
    p = {"minutes": minutes, **({"cam": cam_id} if cam_id else {})}
    entries = pool.rows(f"""{REF}
        SELECT cam_id, max(cam_name) AS cam_name, count(*) AS zone_entries,
               count(DISTINCT track_id) AS people_in_zones, max(observed_at) AS last_entry
        FROM ag_gold.zone_entry, r WHERE observed_at > {WIN} {_cam(cam_id)} GROUP BY cam_id""", **p)
    seen = pool.rows(f"""{REF}
        SELECT cam_id, count(*) AS people_seen,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM last_seen - first_seen)) AS median_visible_s
        FROM ag_silver.track, r WHERE last_seen > {WIN} {_cam(cam_id)} GROUP BY cam_id""", **p)
    alarms = pool.rows(f"""{REF}
        SELECT cam_id, count(*) AS alarms,
               count(*) FILTER (WHERE state = 'NEW') AS unacknowledged,
               count(*) FILTER (WHERE state = 'CLEARED') AS cleared,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY time_to_ack_s) AS median_time_to_ack_s,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_s) AS median_latency_s
        FROM ag_gold.alarm_response, r WHERE raised_at > {WIN} {_cam(cam_id)} GROUP BY cam_id""", **p)
    cams: dict[str, dict] = {}
    for rows in (entries, seen, alarms):
        for r in _clean(rows):
            cams.setdefault(r["cam_id"], {"cam_id": r["cam_id"]}).update(r)
    for c in cams.values():
        for k in ("zone_entries", "people_in_zones", "people_seen", "alarms", "unacknowledged", "cleared"):
            c.setdefault(k, 0)
    tot = {k: sum(c[k] for c in cams.values())
           for k in ("zone_entries", "people_in_zones", "people_seen", "alarms", "unacknowledged", "cleared")}
    overall = _clean(pool.rows(f"""{REF}
        SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY time_to_ack_s) AS median_time_to_ack_s,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_s) AS median_latency_s
        FROM ag_gold.alarm_response, r WHERE raised_at > {WIN} {_cam(cam_id)}""", **p))[0]
    return {"window": window(minutes), "totals": tot | overall,
            "cameras": sorted(cams.values(), key=lambda c: c["cam_id"])}


def timeline(minutes: int = 60, cam_id: str | None = None, bucket_s: int | None = None) -> dict:
    b = bucket_s or bucket_for(minutes)
    p = {"minutes": minutes, "b": b, **({"cam": cam_id} if cam_id else {})}
    bucket = "to_timestamp(floor(extract(epoch FROM {c}) / :b::int) * :b::int)"
    rows = pool.rows(f"""{REF},
        e AS (SELECT {bucket.format(c='observed_at')} AS t, count(*) AS zone_entries
              FROM ag_gold.zone_entry, r WHERE observed_at > {WIN} {_cam(cam_id)} GROUP BY 1),
        s AS (SELECT {bucket.format(c='last_seen')} AS t, count(*) AS people_seen
              FROM ag_silver.track, r WHERE last_seen > {WIN} {_cam(cam_id)} GROUP BY 1),
        a AS (SELECT {bucket.format(c='raised_at')} AS t, count(*) AS alarms
              FROM ag_silver.alarm, r WHERE raised_at > {WIN} {_cam(cam_id)} GROUP BY 1)
        SELECT coalesce(e.t, s.t, a.t) AS t, coalesce(zone_entries, 0) AS zone_entries,
               coalesce(people_seen, 0) AS people_seen, coalesce(alarms, 0) AS alarms
        FROM e FULL JOIN s ON s.t = e.t FULL JOIN a ON a.t = coalesce(e.t, s.t)
        ORDER BY 1""", **p)
    return {"window": window(minutes), "bucket_s": b, "cam_id": cam_id, "series": _clean(rows)}


def sparklines(minutes: int = 60) -> dict[str, list[dict]]:
    """Zone entries per bucket for every camera, for the camera cards."""
    b = bucket_for(minutes)
    rows = pool.rows(f"""{REF}
        SELECT cam_id, to_timestamp(floor(extract(epoch FROM observed_at) / :b::int) * :b::int) AS t, count(*) AS n
        FROM ag_gold.zone_entry, r WHERE observed_at > {WIN} GROUP BY 1, 2 ORDER BY 1, 2""", minutes=minutes, b=b)
    out: dict[str, list[dict]] = {}
    for r in _clean(rows):
        out.setdefault(r["cam_id"], []).append({"t": r["t"], "n": r["n"]})
    return out


def site(minutes: int = 60) -> dict:
    futs = {"summary": _par.submit(summary, minutes), "timeline": _par.submit(timeline, minutes),
            "sparklines": _par.submit(sparklines, minutes), "triage": _par.submit(triage, minutes)}
    return {k: f.result() for k, f in futs.items()}


def zones(cam_id: str, minutes: int = 60) -> list[dict]:
    return _clean(pool.rows(f"""{REF}
        SELECT zone_id, max(zone_name) AS zone_name, count(*) AS entries, count(DISTINCT track_id) AS people,
               min(observed_at) AS first_entry, max(observed_at) AS last_entry,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY box_h_px) AS median_height_px
        FROM ag_gold.zone_entry, r WHERE cam_id = :cam AND observed_at > {WIN}
        GROUP BY zone_id ORDER BY entries DESC""", cam=cam_id, minutes=minutes))


def sizes(cam_id: str, minutes: int = 60) -> list[dict]:
    """How big people appear (box height): a stand-in for distance from the camera."""
    return _clean(pool.rows(f"""{REF}
        SELECT CASE WHEN max_box_h_px < 30 THEN '<30 px (far)' WHEN max_box_h_px < 60 THEN '30-60 px'
                    WHEN max_box_h_px < 120 THEN '60-120 px' ELSE '120+ px (near)' END AS band,
               min(max_box_h_px) AS lo, count(*) AS people
        FROM ag_silver.track, r WHERE cam_id = :cam AND last_seen > {WIN}
        GROUP BY 1 ORDER BY 2""", cam=cam_id, minutes=minutes))


def alarms(minutes: int = 60, cam_id: str | None = None, state: str | None = None, limit: int = 20) -> list[dict]:
    p = {"minutes": minutes, "limit": min(int(limit), 100), **({"cam": cam_id} if cam_id else {}),
         **({"state": state.upper()} if state else {})}
    return _clean(pool.rows(f"""{REF}
        SELECT alarm_id, cam_id, cam_name, zones, people, state, raised_at, acked_at, acked_by, cleared_at,
               latency_s, time_to_ack_s, time_to_clear_s, score
        FROM ag_gold.alarm_response, r WHERE raised_at > {WIN} {_cam(cam_id)}
        {"AND state = :state" if state else ""}
        ORDER BY raised_at DESC LIMIT :limit::int""", **p))


def handoffs(minutes: int = 60, cam_id: str | None = None, limit: int = 20) -> dict:
    """People possibly followed from one camera to a linked one (appearance + walking time; never identity)."""
    p = {"minutes": minutes, "limit": min(int(limit), 100), **({"cam": cam_id} if cam_id else {})}
    where = "AND (from_cam = :cam OR to_cam = :cam)" if cam_id else ""
    total = pool.rows(f"""{REF}
        SELECT from_cam, to_cam, count(*) AS handoffs, round(avg(walk_s)::numeric, 1) AS avg_walk_s
        FROM ag_silver.handoff, r WHERE arrived_at > {WIN} {where} GROUP BY 1, 2 ORDER BY 3 DESC""", **p)
    recent = pool.rows(f"""{REF}
        SELECT from_cam, to_cam, left_at, arrived_at, walk_s, similarity
        FROM ag_silver.handoff, r WHERE arrived_at > {WIN} {where}
        ORDER BY arrived_at DESC LIMIT :limit::int""", **p)
    return {"by_route": _clean(total), "recent": _clean(recent), "window": window(minutes)}


def entries(cam_id: str | None = None, minutes: int = 60, limit: int = 30) -> list[dict]:
    p = {"minutes": minutes, "limit": min(int(limit), 200), **({"cam": cam_id} if cam_id else {})}
    return _clean(pool.rows(f"""{REF}
        SELECT observed_at, cam_id, zone_name, track_id, box_h_px, score, mode
        FROM ag_gold.zone_entry, r WHERE observed_at > {WIN} {_cam(cam_id)}
        ORDER BY observed_at DESC LIMIT :limit::int""", **p))


def triage(minutes: int = 60, cam_id: str | None = None, limit: int = 50) -> dict:
    """What the triage agent decided on each alarm and why, from the audit trail: cleared alarms included.
    One row per alarm (its latest run), with the path of earlier priorities and the officer's verdict."""
    p = {"minutes": minutes, **({"cam": cam_id} if cam_id else {})}
    runs = _clean(pool.rows(f"""{REF}
        SELECT t.alarm_id, t.triaged_at, t.cam_id, t.priority, t.run, t.vision_person, t.vision_activity,
               t.reasons, t.rule, t.look_for, t.model, t.ms,
               a.cam_name, a.zones, a.state, a.raised_at, v.verdict, v.judged_by
        FROM ag_gold.triage_run t
        LEFT JOIN ag_gold.alarm_response a USING (alarm_id)
        LEFT JOIN ag_gold.triage_verdict v USING (alarm_id), r
        WHERE t.triaged_at > {WIN} {_cam(cam_id).replace("cam_id", "t.cam_id")}
        ORDER BY t.triaged_at""", **p))
    by: dict[str, dict] = {}
    for x in runs:  # oldest first, so the last run wins and the path reads in time order
        path = by[x["alarm_id"]]["path"] if x["alarm_id"] in by else []
        if not path or path[-1] != x["priority"]:
            path.append(x["priority"])
        by[x["alarm_id"]] = {**x, "path": path, "runs": x["run"]}
    rows = sorted(by.values(), key=lambda x: x["raised_at"] or x["triaged_at"], reverse=True)
    judged = [x for x in rows if x["verdict"]]
    counts = {pr: sum(1 for x in rows if x["priority"] == pr) for pr in ("Urgent", "Review", "Routine")}
    return {"alarms": rows[: min(int(limit), 200)], "total": len(rows), "by_priority": counts,
            "judged": len(judged), "agreed": sum(1 for x in judged if x["verdict"] == "agree"), "window": window(minutes)}


_par = ThreadPoolExecutor(max_workers=6, thread_name_prefix="dash")


def camera(cam_id: str, minutes: int = 60) -> dict:
    jobs = {"summary": (summary, minutes, cam_id), "timeline": (timeline, minutes, cam_id),
            "zones": (zones, cam_id, minutes), "sizes": (sizes, cam_id, minutes),
            "alarms": (alarms, minutes, cam_id, None, 15), "entries": (entries, cam_id, minutes, 25),
            "triage": (triage, minutes, cam_id)}
    futs = {k: _par.submit(f, *a) for k, (f, *a) in jobs.items()}
    return {k: f.result() for k, f in futs.items()}
