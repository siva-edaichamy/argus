"""Alarm triage: an advisory priority (Routine / Review / Urgent) for each alarm, with its reasons.

It judges the situation (where, when, and what the person does), never the person: no face, age, gender,
ethnicity or clothing goes in, and none comes out. It never hides, acknowledges or clears an alarm; the
security officer decides, and can agree or disagree with each triage (recorded, so its precision can be
measured; until then it is MEASURE).

Off the alarm path, one alarm at a time, in three steps per run:
  1. Look: the vision model says whether the crop shows a person and what they are doing (movement only).
  2. Decide: the code computes the facts (zone, schedule, stay, tripwire, possible links) and the priority
     from a fixed rubric (`rubric`). Only the vision check feeds in: "no person" makes it Routine.
  3. Explain: the model writes 2-3 reasons for that priority from the facts, and what to look for on the
     video. The code drops any reason that quotes a number not in the facts or reads like a field name.
The model does not pick the priority. In testing (2026-10-26) it both under-rated an after-hours stay and
over-rated a busy 24/7 forecourt by reading foot traffic as repeat visits: the shift briefing's lesson again
(agent.Briefing). Code decides, the model looks and words.
A run starts a few seconds after the alarm is raised, again when a handoff touches it, and once more if
someone is still inside 45 s later: at most MAX_RUNS per alarm. A later run can raise the priority but never
lower a Review or Urgent: that assessment is about the moment it was made, and stands until the alarm is cleared.
"""

from __future__ import annotations

import base64
import heapq
import itertools
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

from . import dash
from .agent import _chat

log = logging.getLogger(__name__)

PRIORITIES = ("Routine", "Review", "Urgent")
RANK = {p: i for i, p in enumerate(PRIORITIES)}
MAX_RUNS = 3
LINK_RETRY_S = 15.0  # a site whose link is down asks again this often
LINK_DOWN = ("The language model is at the operations centre, and this site's link to it is down. "
             "Triage resumes when it returns.")
FIRST_S, AGAIN_S = 8.0, 45.0  # first look once the stay has begun; a second look if they are still inside

LOOK_PROMPT = """Image 1 is the best crop of a detection from a perimeter security camera{ir}. Image 2 is the
whole camera picture now (the person may have left it). Answer with JSON only:
{{"person": "yes" | "no" | "unclear", "activity": "<what the figure is doing, 2-6 words>"}}
"activity" describes movement or posture only (walking, standing, running, crouching, climbing). Never
describe the face, body, age, gender, skin, ethnicity, clothing or anything the person carries."""

EXPLAIN_PROMPT = """A perimeter alarm has been triaged {priority} because {rule}. Explain this priority to
the security officer in 2-3 short reasons drawn from the facts below, and say what to look for on the video.

Judge the situation, never the person: only where, when and what they do. Never mention appearance,
clothing, what they carry, age, gender, ethnicity or who they might be. Quote numbers exactly as in the facts;
never estimate. Say "possibly" for any link between cameras. The detector raised this alarm; "vision_check"
is a second look at the crop: word it as "the vision check sees ...", never as "no person detected".
Plain words: no field names, no underscores, no "true" or "false", no clock times.
Answer with JSON only:
{{"reasons": ["<at most 16 words>", "<at most 16 words>", "<optional third>"],
 "look_for": "<starts with 'whether', at most 12 words, e.g. whether anyone is still near the door>"}}

Facts:
"""


def _json(text: str) -> dict:
    """The model wraps JSON in a code fence about half the time."""
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    return json.loads(m.group(0)) if m else {}


def _img(b: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b).decode()}}


NUM = re.compile(r"\d+(?:\.\d+)?")


def _grounded(text: str, facts_text: str) -> bool:
    """Every number in a sentence must appear in the facts: nothing invented."""
    return all(n in facts_text for n in NUM.findall(text))


STAY_S = 30  # a stay this long in a zone is worth a look


def rubric(facts: dict, seen: dict) -> tuple[str, str]:
    """The priority and the rule that set it. Where, when and what they do; nothing about who.
    Zone entries and earlier alarms are left out on purpose: they count foot traffic, not one person returning."""
    if seen["person"] == "no":
        return "Routine", "the vision check sees no person in the crop"
    after_hours, tripwire = facts["zone_armed_only_after_hours"], facts["tripwire_crossed_inward"]
    stayed = facts["people_inside_now"] > 0 and facts["longest_stay_now_s"] >= STAY_S
    if (after_hours or tripwire) and stayed:
        return "Urgent", f"a person is still inside {'a zone armed only after hours' if after_hours else 'past a tripwire'} after {STAY_S} s or more"
    if after_hours and facts["possible_links_between_cameras"]:
        return "Urgent", "a person possibly followed from another camera entered a zone armed only after hours"
    if tripwire:
        return "Review", "a person crossed a tripwire inward"
    if after_hours:
        return "Review", "a person entered a zone armed only after hours"
    if stayed:
        return "Review", f"a person has stayed in the zone for {STAY_S} s or more"
    if seen["person"] == "unclear":
        return "Routine", "the vision check is unclear whether this is a person, and nobody stayed"
    return "Routine", "a brief pass through a zone armed at all hours"


# What the explaining model sees: only the facts the rubric used. Traffic counts read as repeat visits, and the
# alarm's open time read as one person's stay ("walking through the zone for 61 seconds"), so both stay out.
EXPLAIN_FACTS = ("camera", "picture", "zones", "zone_armed_only_after_hours", "tripwire_crossed_inward",
                 "people_inside_now", "longest_stay_now_s", "possible_links_between_cameras")


RAW = re.compile(r"\w_\w|\b(true|false|null)\b", re.IGNORECASE)


def _plain(text: str) -> bool:
    """No field names or JSON values in what the officer reads."""
    return not RAW.search(text)


class Triage(threading.Thread):
    def __init__(self, cfg: Callable[[], dict], book, zones: Callable[[], dict], frame: Callable[[str], bytes | None],
                 hub_ok: Callable[[], bool] = lambda: True):
        super().__init__(name="triage", daemon=True)
        self.cfg, self.book, self.zones, self.frame = cfg, book, zones, frame
        self.hub_ok = hub_ok  # the model runs at the operations centre: a site without its link can't ask it
        self._q: list[tuple[float, int, str]] = []  # (due, seq, alarm_id)
        self._seq = itertools.count()
        self._cv = threading.Condition()
        self.runs = 0

    def request(self, alarm_id: str, delay_s: float = FIRST_S) -> None:
        with self._cv:
            if any(a == alarm_id for _, _, a in self._q):
                return  # already queued: one look covers both reasons
            heapq.heappush(self._q, (time.monotonic() + delay_s, next(self._seq), alarm_id))
            self._cv.notify()

    def run(self) -> None:
        while True:
            with self._cv:
                while not self._q or self._q[0][0] > time.monotonic():
                    self._cv.wait(timeout=max(0.2, self._q[0][0] - time.monotonic()) if self._q else None)
                _, _, alarm_id = heapq.heappop(self._q)
            try:
                self._run(alarm_id)
            except Exception as e:  # model host down, bad answer: the alarm stands, the card says why
                log.warning("triage %s failed: %s", alarm_id, e)
                self.book.set_triage(alarm_id, {"status": "error", "error": "Triage is unavailable for this alarm."})

    # ---------- the three steps ----------
    def facts(self, a: dict) -> dict:
        now = datetime.now(UTC)
        cfg = {z["zone_id"]: z for z in self.zones().get("cameras", {}).get(a["cam_id"], [])}
        zones, after_hours, tripwire = [], False, False
        for zid, name in a["zones"].items():
            z = cfg.get(zid, {})
            pol = z.get("policy") or {}
            sch = pol.get("schedule") or {"mode": "always"}
            armed = "always" if sch.get("mode") == "always" else f"{sch['start']}-{sch['end']} only"
            after_hours |= sch.get("mode") == "window"
            tripwire |= z.get("kind") == "tripwire"
            zones.append({"name": name, "kind": z.get("kind", "area"), "armed": armed})
        stays = [(now - t).total_seconds() for t in a["inside_since"]]
        try:  # earlier alarms here in the last hour; the record may be a few seconds behind
            earlier = sum(1 for x in dash.alarms(60, a["cam_id"], limit=100) if x.get("alarm_id") != a["alarm_id"])
        except Exception:
            earlier = None
        routes: dict[str, int] = {}
        for st in a["trail"]:
            r = (f"possibly seen next on {st['to_cam']} ({st['to_cam_name']})" if st["dir"] == "next"
                 else f"possibly arrived from {st['from_cam']} ({st['from_cam_name']})")
            routes[r] = routes.get(r, 0) + 1
        return {
            "camera": f"{a['cam_id']} ({a['cam_name']})",
            "picture": "thermal" if a["mode"] == "ir" else "daylight",
            "zones": zones,
            "zone_armed_only_after_hours": after_hours,
            "tripwire_crossed_inward": tripwire,
            "alarm_open_for_s": int((now - a["raised_at"]).total_seconds()),
            "people_inside_now": len(stays),
            "longest_stay_now_s": int(max(stays)) if stays else 0,
            "zone_entries_since_raised": a["entries"],
            "earlier_alarms_on_this_camera_last_hour": earlier,
            "possible_links_between_cameras": [{"route": r, "times": n} for r, n in routes.items()],
        }

    def look(self, a: dict) -> dict:
        frame = self.frame(a["cam_id"])
        content = [{"type": "text", "text": LOOK_PROMPT.format(ir=" (thermal)" if a["mode"] == "ir" else "")}, _img(a["crop"])]
        if frame:
            content.append(_img(frame))
        out = _json(_chat(self.cfg(), [{"role": "user", "content": content}], [])["choices"][0]["message"].get("content"))
        person = out.get("person") if out.get("person") in ("yes", "no", "unclear") else "unclear"
        return {"person": person, "activity": str(out.get("activity") or "")[:60]}

    def assess(self, facts: dict, seen: dict) -> dict:
        prio, rule = rubric(facts, seen)
        text = json.dumps({**{k: facts[k] for k in EXPLAIN_FACTS}, "vision_check": seen})
        allowed = text + f" {STAY_S} " + rule  # the rule's own words and threshold may be quoted
        prompt = EXPLAIN_PROMPT.format(priority=prio, rule=rule) + text
        out = _json(_chat(self.cfg(), [{"role": "user", "content": prompt}], [])["choices"][0]["message"].get("content"))
        reasons = [str(r).strip() for r in (out.get("reasons") or []) if str(r).strip()][:3]
        kept = [r for r in reasons if _grounded(r, allowed) and _plain(r)]
        check = str(out.get("look_for") or out.get("check") or "").strip()
        if check and not (_grounded(check, allowed) and _plain(check)):
            check = ""
        notes = []
        if len(kept) < len(reasons):
            notes.append(f"{len(reasons) - len(kept)} reason(s) dropped: numbers not in the facts, or field names")
        if not kept:  # the model gave nothing usable: the rule itself is the reason
            kept = [rule[0].upper() + rule[1:] + "."]
        return {"priority": prio, "rule": rule, "reasons": kept, "check": check, "notes": notes}

    def _run(self, alarm_id: str) -> None:
        a = self.book.triage_input(alarm_id)
        if a is None or a["state"] == "CLEARED" or not a["crop"]:
            return
        prev = a.get("triage") or {}
        if prev.get("runs", 0) >= MAX_RUNS:
            return
        if not self.hub_ok():
            # Not a failed look: the alarm stays in Needs review (untriaged alarms are never lowered), its pop-up
            # shows, and triage looks again once the link returns.
            if not prev.get("priority") and prev.get("status") != "error":  # a look already made stands
                self.book.set_triage(alarm_id, {**prev, "status": "error", "error": LINK_DOWN})
            self.request(alarm_id, LINK_RETRY_S)
            return
        t0 = time.perf_counter()
        self.book.set_triage(alarm_id, {**prev, "status": "pending"}, emit=False)
        seen = self.look(a)
        facts = self.facts(a)
        res = self.assess(facts, seen)
        self.runs += 1
        now_iso = datetime.now(UTC).isoformat()
        if RANK.get(prev.get("priority"), 0) > RANK[res["priority"]]:
            # Never lowered (user decision 2026-10-29): Review or Urgent is about the moment it was assessed. A
            # person who has since left the zone, or the view, still needs looking at; the later look is kept
            # beside the assessment, which stands until the security officer clears the alarm.
            self.book.set_triage(alarm_id, {
                **prev, "status": "done", "runs": prev.get("runs", 0) + 1,
                "later": {"priority": res["priority"], "rule": res["rule"], "seen": seen, "at": now_iso}})
            return
        # the officer's verdict stands while the priority does; a changed priority asks again
        same = prev.get("priority") == res["priority"]
        self.book.set_triage(alarm_id, {
            "status": "done", **res, "seen": seen, "facts": facts, "at": now_iso,
            "runs": prev.get("runs", 0) + 1, "ms": round((time.perf_counter() - t0) * 1000),
            "model": self.cfg()["model"], "prior": prev.get("priority"),
            **{k: prev.get(k) if same else None for k in ("verdict", "verdict_by", "verdict_at")},
        })
        if facts["people_inside_now"] and prev.get("runs", 0) == 0:
            self.request(alarm_id, AGAIN_S)  # still inside: look again once the stay is longer
