"""Ask Argus: a chat agent that answers questions about the camera feeds with read-only tools.

The model (Gemma 4 26B, US) never writes SQL and never acts: it picks from a fixed set of query
tools (tw_console.dash + live console state) and answers from what they return. It describes activity;
it never identifies anyone. OpenAI-compatible endpoint: the Tanzu GenAI proxy (bound `tw-vlm`) or,
in dev, Ollama directly (TW_LLM_BASE_URL).
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from . import dash

log = logging.getLogger(__name__)
MAX_STEPS = 6


def llm_config() -> dict:
    reasoning = os.environ.get("TW_LLM_REASONING", "none")  # none | low | medium | high | "" (don't send)
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "genai" in svc.get("tags", []) or svc.get("label") in ("genai", "ai-models"):
                c = svc["credentials"]
                ep = c.get("endpoint", c)
                return {"base": ep["api_base"].rstrip("/"), "key": ep.get("api_key"),
                        "model": c.get("model_name") or os.environ.get("TW_LLM_MODEL", "gemma4:26b"), "reasoning": reasoning}
    return {"base": os.environ.get("TW_LLM_BASE_URL", "").rstrip("/"), "key": os.environ.get("TW_LLM_API_KEY"),
            "model": os.environ.get("TW_LLM_MODEL", "gemma4:26b"), "reasoning": reasoning}


def _chat(cfg: dict, messages: list[dict], tools: list[dict]) -> dict:
    req = urllib.request.Request(
        f"{cfg['base']}/chat/completions",
        data=json.dumps({"model": cfg["model"], "messages": messages, "tools": tools, "temperature": 0.1,
                         # Gemma 4 reasons at length before each tool call; off cuts a 2-step answer ~4x
                         **({"reasoning_effort": cfg["reasoning"]} if cfg.get("reasoning") else {})}).encode(),
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {cfg['key']}"} if cfg["key"] else {})})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def _fn(name: str, desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required or []}}}


WINDOW = {"type": "integer", "description": "How far back to look, in minutes (60 = last hour, 1440 = last day)."}
CAM = {"type": "string", "description": "Camera id: cam1, cam2, cam3, cam4 or cam5. Omit for all cameras."}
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

    def ask(self, question: str, history: list[dict], tz_offset_min: int, cams: list[dict]) -> dict:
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
                self.asked += 1
                return {"answer": (msg.get("content") or "").strip() or "I couldn't produce an answer.",
                        "steps": steps, "model": self.cfg["model"], "ms": round((time.perf_counter() - t0) * 1000)}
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
                "model": self.cfg["model"], "ms": round((time.perf_counter() - t0) * 1000)}
