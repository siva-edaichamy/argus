"""Ask Argus: a chat agent that answers questions about the camera feeds with read-only tools.

The model (Gemma 4 26B, US) never writes SQL and never acts: it picks from a fixed set of query
tools (ag_console.dash + live console state) and answers from what they return. It describes activity;
it never identifies anyone. OpenAI-compatible endpoint: the Tanzu GenAI proxy (bound `ag-vlm`) or,
in dev, Ollama directly (AG_LLM_BASE_URL).
"""

from __future__ import annotations

import json
import logging
import os
import ssl
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from . import dash

log = logging.getLogger(__name__)
MAX_STEPS = 6


def llm_config() -> dict:
    reasoning = os.environ.get("AG_LLM_REASONING", "none")  # none | low | medium | high | "" (don't send)
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "genai" in svc.get("tags", []) or svc.get("label") in ("genai", "ai-models"):
                c = svc["credentials"]
                ep = c.get("endpoint", c)
                # the proxy speaks OpenAI on its own path; plain api_base 404s on /chat/completions
                base = ep.get("openai_api_base") or ep["api_base"]
                return {"base": base.rstrip("/"), "key": ep.get("api_key"),
                        "model": c.get("model_name") or os.environ.get("AG_LLM_MODEL", "gemma4:26b"), "reasoning": reasoning}
    return {"base": os.environ.get("AG_LLM_BASE_URL", "").rstrip("/"), "key": os.environ.get("AG_LLM_API_KEY"),
            "model": os.environ.get("AG_LLM_MODEL", "gemma4:26b"), "reasoning": reasoning}


def _tls() -> ssl.SSLContext:
    """The system CAs plus the foundation's own (CF mounts them at CF_SYSTEM_CERT_PATH), which sign the GenAI
    proxy's certificate on *.sys."""
    ctx = ssl.create_default_context()
    for crt in sorted(Path(os.environ.get("CF_SYSTEM_CERT_PATH", "/etc/cf-system-certificates")).glob("*.crt")):
        try:
            ctx.load_verify_locations(crt)
        except ssl.SSLError as e:
            log.warning("CA %s not loaded: %s", crt.name, e)
    return ctx


TLS = _tls()


def _chat(cfg: dict, messages: list[dict], tools: list[dict]) -> dict:
    req = urllib.request.Request(
        f"{cfg['base']}/chat/completions",
        data=json.dumps({"model": cfg["model"], "messages": messages, **({"tools": tools} if tools else {}),
                         "temperature": 0.1,
                         # Gemma 4 reasons at length before each tool call; off cuts a 2-step answer ~4x
                         **({"reasoning_effort": cfg["reasoning"]} if cfg.get("reasoning") else {})}).encode(),
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {cfg['key']}"} if cfg["key"] else {})})
    with urllib.request.urlopen(req, timeout=180, context=TLS) as r:
        return json.load(r)


def _fn(name: str, desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required or []}}}


WINDOW = {"type": "integer", "description": "How far back to look, in minutes (60 = last hour, 1440 = last day)."}
CAM = {"type": "string", "description": "Camera id, e.g. cam1 or cam6 (see the camera list). Omit for all cameras."}
TOOLS = [
    _fn("live_status", "ONLY for 'right now' questions (not for any past window): per camera whether it is live, how many people are in view, "
        "and the open alarms (state, zone, people, when raised).", {}),
    _fn("detection_summary", "Totals over a time window, overall and per camera: people seen, zone entries "
        "(a person inside a protected zone for at least 1 s), people in zones, alarms, unacknowledged alarms, "
        "median time to acknowledge, median alarm latency.", {"window_minutes": WINDOW, "cam_id": CAM}, ["window_minutes"]),
    _fn("activity_timeline", "Counts per time bucket (zone entries, people seen, alarms) to see when activity "
        "happened or peaked.", {"window_minutes": WINDOW, "cam_id": CAM,
                                "bucket_minutes": {"type": "integer", "description": "Bucket size in minutes (optional)."}},
        ["window_minutes"]),
    _fn("zone_activity", "For one camera: each protected zone with entries, distinct people, first and last entry, "
        "and how many people appeared far / near (box height bands).", {"cam_id": CAM, "window_minutes": WINDOW},
        ["cam_id", "window_minutes"]),
    _fn("list_alarms", "Alarms in a window, newest first, with state, zones, people, raised / acknowledged / "
        "cleared times, time to acknowledge.", {"window_minutes": WINDOW, "cam_id": CAM,
        "state": {"type": "string", "enum": ["NEW", "ACKNOWLEDGED", "CLEARED"]},
        "limit": {"type": "integer"}}, ["window_minutes"]),
    _fn("list_handoffs", "People possibly followed from one camera to a linked camera (cam6 Bus lot <-> cam7 Bus "
        "station entrance) in a window: counts per route with average walking time, and the latest handoffs with "
        "similarity. A handoff is a possible match from appearance and walking time, never an identification.",
        {"window_minutes": WINDOW, "cam_id": CAM}, ["window_minutes"]),
]


class Agent:
    def __init__(self, live: Callable[[], dict]):
        self.live = live
        self.cfg = llm_config()
        self.asked = 0       # questions answered, for the Stack view
        self.tool_calls = 0

    @property
    def configured(self) -> bool:
        return bool(self.cfg["base"])

    def _run_tool(self, name: str, a: dict) -> object:
        w = max(1, min(int(a.get("window_minutes") or 60), 7 * 1440))
        cam = a.get("cam_id") or None
        if name == "live_status":
            return self.live()
        if name == "detection_summary":
            return dash.summary(w, cam)
        if name == "activity_timeline":
            bm = a.get("bucket_minutes")
            return dash.timeline(w, cam, int(bm) * 60 if bm else None)
        if name == "zone_activity":
            if not cam:
                return {"error": "cam_id is required"}
            return {"zones": dash.zones(cam, w), "people_by_size": dash.sizes(cam, w), "window": dash.window(w)}
        if name == "list_alarms":
            return dash.alarms(w, cam, a.get("state"), a.get("limit") or 10)
        if name == "list_handoffs":
            return dash.handoffs(w, cam)
        return {"error": f"unknown tool {name}"}

    def _system(self, tz: timezone, cams: list[dict]) -> str:
        now = datetime.now(tz)
        lines = [f"- {c['cam']} \"{c['name']}\" ({'thermal IR' if c['mode'] == 'ir' else 'daylight'}), zones: "
                 + ", ".join(z["name"] for z in c.get("zones", [])) for c in cams]
        return f"""You are Argus, the operations assistant for a perimeter camera system. You answer the
security officer's questions about what the cameras detected. Local time now: {now:%Y-%m-%d %H:%M} ({now:%Z}).

Cameras:
{chr(10).join(lines) or '- (camera list unavailable)'}

Terms: a "zone entry" is a person whose feet stayed inside a protected zone for at least 1 second. An alarm
is raised on a camera's first zone entry and gathers anyone else who enters while it is open; the security officer
acknowledges and then clears it. "People seen" counts everyone the detector tracked, in or out of zones.

Rules:
- Questions about a past period ("last 10 minutes", "today", "since 18:00") use detection_summary,
  activity_timeline, zone_activity or list_alarms. live_status is only for "right now".
- Get every number from a tool. Never estimate or invent figures. If the tools do not cover the question,
  say what you can and cannot tell from the data.
- Never identify or speculate about who a person is. Track ids are anonymous and only valid within one camera.
- Appearance descriptions (clothing) are not recorded yet. Thermal cameras cannot see colour.
- A handoff (list_handoffs) is a *possible* match that the same person walked between two linked cameras.
  Always word it as "possibly"; never say it is certainly the same person.
- "People seen" has only been recorded since the time given in people_seen_recorded_since; mention it if the
  window starts earlier.
- You are read-only. To acknowledge or clear alarms the security officer uses the console buttons.
- All times in tool results are already local time. Quote them as HH:MM.
- Be brief: answer first in one sentence, then up to 4 short bullets. Refer to cameras as cam3 (Building rear - loading)."""

    @staticmethod
    def _localise(v, tz: timezone):
        if isinstance(v, dict):
            return {k: Agent._localise(x, tz) for k, x in v.items()}
        if isinstance(v, list):
            return [Agent._localise(x, tz) for x in v]
        if isinstance(v, str) and len(v) >= 19 and v[4] == "-" and v[10] == "T":
            try:
                return datetime.fromisoformat(v).astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                return v
        return v

    def ask(self, question: str, history: list[dict], tz_offset_min: int, cams: list[dict], count: bool = True) -> dict:
        tz = timezone(timedelta(minutes=-tz_offset_min))  # JS getTimezoneOffset sign convention
        t0 = time.perf_counter()
        msgs = [{"role": "system", "content": self._system(tz, cams)}]
        msgs += [{"role": m["role"], "content": str(m["content"])[:2000]}
                 for m in history[-8:] if m.get("role") in ("user", "assistant")]
        msgs.append({"role": "user", "content": question[:2000]})
        steps: list[dict] = []
        nudged = False
        for _ in range(MAX_STEPS):
            msg = _chat(self.cfg, msgs, TOOLS)["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not calls and not steps and not nudged:
                # Answered from nothing. Seen with reasoning off: "no activity" without querying. Send it back once.
                nudged = True
                msgs += [{"role": "assistant", "content": msg.get("content") or ""},
                         {"role": "user", "content": "Check the data with the tools before answering. Only skip the "
                          "tools if the question is not about camera activity at all."}]
                continue
            if not calls:
                self.asked += count
                return {"answer": (msg.get("content") or "").strip() or "I couldn't produce an answer.",
                        "steps": steps, "model": self.cfg["model"], "ms": round((time.perf_counter() - t0) * 1000),
                        "at": datetime.now(UTC).isoformat()}
            msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for call in calls:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except ValueError:
                    args = {}
                s0 = time.perf_counter()
                try:
                    out = self._localise(self._run_tool(name, args), tz)
                except Exception as e:  # a failed query is reported to the model, which says so
                    log.warning("tool %s failed: %s", name, e)
                    out = {"error": f"query failed: {type(e).__name__}"}
                steps.append({"tool": name, "args": args, "ms": round((time.perf_counter() - s0) * 1000)})
                self.tool_calls += 1
                msgs.append({"role": "tool", "tool_call_id": call.get("id", name), "name": name,
                             "content": json.dumps(out, default=str)[:12000]})
        return {"answer": "That needed more steps than I allow; try a narrower question.", "steps": steps,
                "model": self.cfg["model"], "ms": round((time.perf_counter() - t0) * 1000),
                "at": datetime.now(UTC).isoformat()}


BRIEF_PROMPT = """Write the security officer's shift briefing from the facts below (JSON). Use only these
facts and their numbers; never add, estimate or infer anything else. Exactly 3 bullets, at most 16 words each,
most important first: alarms that need review; the busiest camera and how busy; anything else notable, such
as possible handoffs between cameras (always "possible", never certain). Alarms triaged Routine are open but
do not need review: give their count in the first bullet, as routine, never as needing attention. Use digits. Refer to a camera as
cam6 (Bus lot). No heading, no closing sentence. Never identify anyone.

Facts:
"""


class Briefing(threading.Thread):
    """A short summary of the last hour for the console's right pane.

    The code gathers the facts (live alarms from the console, the last hour from Greenplum) and the model
    only words them, with no tools: a card nobody asked for must not pick the wrong number. When the model
    chose its own tools, it once named the wrong busiest camera (2026-10-23).
    Written only while someone is looking: a viewer asking for it starts a new one when the current one is
    older than AG_BRIEF_EVERY_S (300 s), or at once on refresh. Read-only, off the alarm path, one at a time.
    """

    def __init__(self, agent: "Agent", cams: Callable[[], list[dict]], every_s: float | None = None,
                 hub_ok: Callable[[], bool] = lambda: True):
        super().__init__(name="briefing", daemon=True)
        self.agent, self.cams = agent, cams
        self.hub_ok = hub_ok  # a site's link to the operations centre, where the record and the model are
        self.every_s = every_s or float(os.environ.get("AG_BRIEF_EVERY_S", "300"))
        self._want = threading.Event()
        self.text: str | None = None
        self.at: datetime | None = None
        self.facts_at: datetime | None = None
        self.ms = 0
        self.facts_used: dict | None = None
        self.busy = False
        self.error: str | None = None

    def view(self, enabled: bool) -> dict:
        stale = self.at is None or (datetime.now(UTC) - self.at).total_seconds() > self.every_s
        if enabled and stale and not self.busy:
            self._want.set()
        # facts_at is when the facts were gathered: the card shows that hour and its age, not the write time
        return {"enabled": enabled, "text": self.text, "at": self.at.isoformat() if self.at else None,
                "facts_at": self.facts_at.isoformat() if self.facts_at else None, "window_min": 60,
                "ms": self.ms, "busy": self.busy or (enabled and stale), "error": self.error, "facts": self.facts_used,
                "every_s": self.every_s}

    def refresh(self) -> None:
        self._want.set()

    def facts(self) -> dict:
        """Everything the briefing may say, computed here, not by the model."""
        live = self.agent.live()
        names = {c["cam_id"]: c["name"] for c in live["cameras"]}
        open_ = live["open_alarms"]
        review = [a for a in open_ if a.get("triage") != "Routine"]
        now = {
            "alarms_open_now": len(open_),
            "alarms_needing_review_now": [f"{a['cam_id']} ({a['cam_name']})" + (f", {a['triage']}" if a.get("triage") else "")
                                          for a in review],
            "routine_alarms_open_now": len(open_) - len(review),
            "alarms_waiting_for_acknowledgement": [f"{a['cam_id']} ({a['cam_name']})" for a in open_ if a["state"] == "NEW"],
            "people_in_a_zone_now": [f"{a['cam_id']} ({a['cam_name']})" for a in open_ if a.get("inside")],
            "cameras_not_live": [f"{c['cam_id']} ({c['name']})" for c in live["cameras"] if c["state"] != "live"],
        }
        s = dash.summary(60)
        per_cam = sorted(s["cameras"], key=lambda c: -(c.get("zone_entries") or 0))
        busiest = per_cam[0] if per_cam and per_cam[0].get("zone_entries") else None
        hand = dash.handoffs(60)["by_route"]
        # the same split as the Alarms pane: Routine folds away, everything else (untriaged too) needs review
        return now | {
            "last_hour": {"zone_entries": s["totals"].get("zone_entries"), "alarms_raised": s["totals"].get("alarms"),
                          "people_seen": s["totals"].get("people_seen")},
            "busiest_camera_last_hour": busiest and {"camera": f"{busiest['cam_id']} ({busiest['cam_name']})",
                                                     "zone_entries": busiest["zone_entries"]},
            "possible_handoffs_last_hour": [{"from": f"{h['from_cam']} ({names.get(h['from_cam'], h['from_cam'])})",
                                             "to": f"{h['to_cam']} ({names.get(h['to_cam'], h['to_cam'])})",
                                             "count": h["handoffs"]} for h in hand],
        }

    def run(self) -> None:
        while True:
            self._want.wait()
            self._want.clear()
            if not self.hub_ok():  # keep the last briefing; the card says why there is no new one
                self.error, self.at = "The language model is at the operations centre, and this site's link to it is down. The briefing resumes when it returns.", datetime.now(UTC)
                continue
            self.busy = True
            try:
                t0, facts_at = time.perf_counter(), datetime.now(UTC)
                facts = self.facts()
                # the card's metrics are these facts: they show even if the model doesn't answer
                self.facts_used, self.facts_at = facts, facts_at
                msg = _chat(self.agent.cfg, [{"role": "user", "content": BRIEF_PROMPT + json.dumps(facts)}], [])
                text = (msg["choices"][0]["message"].get("content") or "").strip()
                self.text, self.error = text or None, None if text else "No briefing came back."
                self.ms = round((time.perf_counter() - t0) * 1000)
            except Exception as e:  # model host down: keep the last briefing, say why there is no new one
                log.warning("briefing failed: %s", e)
                self.error = "The language model did not answer."
            finally:
                self.at, self.busy = datetime.now(UTC), False
