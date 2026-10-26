// Stack view: the target architecture as a project manager would draw it, with live numbers on each box.
// Cameras > Tanzu Platform apps > Tanzu RabbitMQ > Tanzu Data Intelligence, all on VCF, inference from
// VCF Private AI Foundation. Drawn as the target deployment (no Live/Planned badges), on a fixed
// 1360x900 canvas that is scaled to the window; arrows are SVG, boxes are HTML.
"use strict";

const ICON = {
  cam: '<path d="M3 8h11l3-3v14l-3-3H3z"/><circle cx="8.5" cy="12" r="2.4"/>',
  pre: '<path d="M3 12h3l2-5 3 10 3-7 2 2h5"/>',
  eye: '<path d="M2 12c2.8-4.4 6.2-6.6 10-6.6s7.2 2.2 10 6.6c-2.8 4.4-6.2 6.6-10 6.6S4.8 16.4 2 12z"/><circle cx="12" cy="12" r="3"/>',
  zone: '<path d="M4 6l6-2 9 3-2 11-9 2-5-6z" stroke-dasharray="3 2.5"/><circle cx="11" cy="12" r="1.8"/>',
  bus: '<path d="M3 8h13M3 12h18M3 16h13"/><path d="M17 5l3 3-3 3M19 13l2 3-2 3"/>',
  bell: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M8 20h8M12 16v4M7 12l3-3 2 2 4-4"/>',
  db: '<ellipse cx="12" cy="6" rx="7" ry="2.6"/><path d="M5 6v12c0 1.4 3.1 2.6 7 2.6s7-1.2 7-2.6V6M5 12c0 1.4 3.1 2.6 7 2.6s7-1.2 7-2.6"/>',
  flow: '<path d="M4 7h6a4 4 0 0 1 4 4v2a4 4 0 0 0 4 4h2"/><circle cx="4" cy="7" r="1.6"/><circle cx="20" cy="17" r="1.6"/>',
  bolt: '<path d="M13 3L5 13h6l-1 8 8-10h-6z"/>',
  lake: '<path d="M3 15c2 0 2-1.5 4.5-1.5S10 15 12 15s2-1.5 4.5-1.5S19 15 21 15M3 19c2 0 2-1.5 4.5-1.5S10 19 12 19s2-1.5 4.5-1.5S19 19 21 19"/><path d="M8 11l4-6 4 6"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  chat: '<path d="M4 5h16v11H9l-5 4z"/><path d="M8 9.5h8M8 12.5h5"/>',
  user: '<circle cx="12" cy="8" r="3.6"/><path d="M4.5 20c.8-4 3.8-6 7.5-6s6.7 2 7.5 6"/>',
  tri: '<path d="M12 3l9 16H3z"/><path d="M12 9v4.5M12 16.2v.3"/>',
};

const W = 1360, H = 900, NH = 104;
// Containers: [class, x, y, w, h, label, note]
const BOXES = [
  ["vcf", 205, 140, 1140, 745, "VCF Edge", ""],
  ["tp", 228, 180, 612, 410, "Tanzu Platform", ""],
  ["app", 246, 372, 576, 196, "Argus vision app", "one instance per camera"],
  ["tdi", 1065, 180, 265, 690, "Tanzu Data Intelligence", ""],
  ["paif", 228, 612, 612, 190, "VCF Private AI Foundation with NVIDIA", ""],
];
// Boxes: id -> [x, y, w, kind, icon, title, subtitle, tech]. kind: hot = on the alert path, ai = inference.
const NODES = {
  op: [610, 12, 200, "hot", "user", "Security officer", "Makes every decision", "Web browser · HTTPS"],
  cam: [20, 430, 160, "hot", "cam", "Cameras", "Perimeter video", "Any RTSP camera"],
  pre: [262, 430, 160, "hot", "pre", "Motion Detector", "Skips still frames", "CPU · no model"],
  eye: [452, 430, 160, "hot", "eye", "Motion Analyzer", "Finds people in frames", "RF-DETR via Triton"],
  zone: [642, 430, 160, "hot", "zone", "Follow & Check Zones", "Tracks people in zones", "Lines · areas · hours"],
  bell: [610, 222, 200, "hot", "bell", "Argus Console", "Alarms, wall, dashboard, Ask", "Separate web app"],
  tri: [330, 214, 200, "ai", "tri", "Triage agent", "Routine · Review · Urgent", "Code rule · model words"],
  bus: [868, 430, 170, "hot", "bus", "Tanzu RabbitMQ", "Event bus, kept for replay", "Streams · never video"],
  gem: [1080, 225, 235, "", "bolt", "GemFire", "Open alarms, live tracks, fingerprints", "In-memory hot state"],
  scdf: [1080, 430, 235, "", "flow", "Data Flow", "Streams events into the warehouse", "Spring Cloud Data Flow"],
  db: [1080, 556, 235, "", "db", "Greenplum", "Every event and decision, analysed", "Analysis in-database"],
  lake: [1080, 682, 235, "", "lake", "Tanzu Data Lake", "Clips of alarms that need review", "Written through Greenplum (PXF)"],
  llm: [255, 664, 170, "ai", "chat", "Language model", "Ask, briefing, triage", "Gemma 4 26B · Google"],
  det: [447, 664, 170, "ai", "chip", "Vision models", "RF-DETR · OSNet-AIN", "On Triton"],
};
// Arrows: [wire id, kind, both ways, points, label lines, label x, y, anchor]
const EDGES = [
  ["op", "alert", true, [[710, 116], [710, 222]], ["Alerts · snapshots", "Acknowledge · clear"], 720, 160, "start"],
  ["pre", "alert", false, [[180, 482], [262, 482]], ["RTSP video"], 221, 472, "middle"],
  ["eye", "alert", false, [[422, 482], [452, 482]], [], 0, 0, ""],
  ["zone", "alert", false, [[612, 482], [642, 482]], [], 0, 0, ""],
  ["bus", "alert", false, [[802, 482], [868, 482]], ["Zone", "events"], 835, 458, "middle"],
  ["bell", "alert", true, [[953, 430], [953, 258], [810, 258]], ["Alarms · zone settings"], 872, 249, "middle"],
  ["scdf", "flow", false, [[1038, 482], [1080, 482]], [], 0, 0, ""],
  ["gem", "flow", false, [[1197, 430], [1197, 329]], ["Hot state"], 1206, 385, "start"],
  ["db", "flow", false, [[1197, 534], [1197, 556]], [], 0, 0, ""],
  ["lake", "flow", false, [[1197, 660], [1197, 682]], [], 0, 0, ""],
  ["q", "flow", true, [[810, 304], [1052, 304], [1052, 608], [1080, 608]], ["Dashboard · Ask queries"], 878, 296, "middle"],
  ["det", "infer", true, [[532, 534], [532, 664]], ["Frames → people"], 541, 602, "start"],
  ["llm", "infer", true, [[650, 326], [650, 342], [237, 342], [237, 716], [255, 716]], ["Ask · briefing · triage: crop + facts → words"], 444, 360, "middle"],
  ["tri", "flow", true, [[610, 290], [530, 290]], ["Alarm", "priority"], 570, 266, "middle"],
  ["trillm", "infer", false, [[350, 318], [350, 342]], [], 0, 0, ""],
];

const METRIC = {
  cam: () => `${S.cameras.filter((c) => c.state === "live").length}/${S.cameras.length || "–"} live`,
  pre: () => prefilterMetric(),
  eye: () => `${inViewNow()} people in view`,
  zone: () => { const n = Object.keys(S.occupied).length; return `${n} camera${n === 1 ? "" : "s"} occupied`; },
  bell: () => `${S.alarms.filter((a) => a.state !== "CLEARED").length} open alarms`,
  bus: () => `${ST.rate ?? "—"} events / min`,
  db: () => `${num(ST.rows?.zone_events)} events stored`,
  det: () => `${avgDet()} ms per frame`,
  llm: () => `${ST.agent?.questions ?? 0} questions answered`,
  tri: () => ST.triage?.on ? `${num(ST.rows?.triaged)} alarms triaged` : "off: no language model",
  lake: () => ST.clips?.on ? `${num(ST.rows?.clips)} alarm clips${ST.clips.failed ? ` · ${ST.clips.failed} not stored` : ""}` : "clips off",
  gem: () => `${ST.follow?.held ?? 0} fingerprints · ${ST.follow?.links ?? 0} handoffs`,
};

const MODELS = [
  ["Find people in each frame", "RF-DETR Medium", "Roboflow · US", "Apache-2.0"],
  ["Answer questions (Ask)", "Gemma 4 26B", "Google · US", "Gemma terms*"],
  ["Triage each alarm: check the crop, word the reasons", "Gemma 4 26B (vision)", "Google · US", "Gemma terms*"],
  ["Describe clothing on an alarm", "Gemma 4 26B (vision)", "Google · US", "Gemma terms*"],
  ["Follow a person across cameras", "OSNet-AIN", "QMUL · UK", "MIT code, research weights*"],
];

const ST = { rows: null, agent: null, rate: null, hist: [], lastEvents: null, lastTriage: null, timer: null };

// Triage, step by step (triage.py). The rule list mirrors rubric(); change both together.
const TRIAGE_STEPS = [
  ["Look", "The vision model gets the alarm's crop and the camera's picture now, and says whether it is a person and how they move. Nothing about who they are."],
  ["Decide", "A fixed rule, written in code, sets the priority from where, when and how long. The model never picks it: in testing it misread busy foot traffic as repeat visits."],
  ["Explain", "The model words two or three reasons and what to look for on the video, from the rule's facts only. Any reason quoting a number not in the facts is dropped."],
];
const TRIAGE_RULES = [
  ["Urgent", "Still inside an after-hours zone, or past a tripwire, after 30 s; or possibly followed from another camera into an after-hours zone"],
  ["Review", "Crossed a tripwire, entered an after-hours zone, or stayed 30 s or more"],
  ["Routine", "A brief pass through a zone armed at all hours, or the vision check sees no person"],
];

function avgDet() {
  const d = S.cameras.filter((c) => c.state === "live" && c.detector).map((c) => c.det_ms);
  return d.length ? Math.round(d.reduce((a, b) => a + b, 0) / d.length) : "—";
}
function inViewNow() { return S.cameras.reduce((n, c) => n + (c.state === "live" ? c.tracks || 0 : 0), 0); }
function prefilterMetric() {
  const on = S.cameras.filter((c) => c.state === "live" && c.prefilter?.on);
  if (!on.length) return "prefilter off";
  const pct = Math.round(on.reduce((a, c) => a + c.prefilter.skipped_pct, 0) / on.length);
  return `${pct}% GPU work skipped`;
}

function diagram() {
  const box = ([cls, x, y, w, h, label, note]) =>
    `<div class="cb ${cls}" style="left:${x}px;top:${y}px;width:${w}px;height:${h}px">
      <div class="cb-l">${label}${note ? ` <em>· ${note}</em>` : ""}</div></div>`;
  const nd = ([id, [x, y, w, kind, ic, title, sub, tech]]) =>
    `<div class="nd ${kind}" data-step="${id}" style="left:${x}px;top:${y}px;width:${w}px;height:${NH}px">
      <svg class="ic" viewBox="0 0 24 24">${ICON[ic]}</svg><h4>${title}</h4><p>${sub}</p><code>${tech}</code>
      ${METRIC[id] ? `<b data-m="${id}"></b>` : ""}</div>`;
  const edge = ([id, kind, both, pts, lines, lx, ly, anchor]) => {
    const d = "M" + pts.map((p) => p.join(",")).join(" L");
    const text = lines.map((t, i) => `<text x="${lx}" y="${ly + i * 16}" text-anchor="${anchor}">${t}</text>`).join("");
    return `<path class="e ${kind}" data-wire="${id}" d="${d}" marker-end="url(#m-${kind})"${both ? ` marker-start="url(#m-${kind})"` : ""}/>${text}`;
  };
  const marker = (k) => `<marker id="m-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" class="mk ${k}"/></marker>`;
  return `<div class="arch" style="width:${W}px;height:${H}px">
    <div class="legend-k"><span><i class="alert"></i>Alert path</span><span><i class="flow"></i>Supporting flow</span><span><i class="infer"></i>AI inference</span></div>
    <div class="onsite"><svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>Nothing leaves the site<span>No cloud service, no internet at runtime</span></div>
    ${BOXES.map(box).join("")}
    <svg class="wires" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><defs>${["alert", "flow", "infer"].map(marker).join("")}</defs>${EDGES.map(edge).join("")}</svg>
    ${Object.entries(NODES).map(nd).join("")}
    <div class="tdi-note" style="left:1080px;top:800px;width:235px">Analysis runs on TDI, next to the data: dashboards, alarm response times, audit, the Ask agent's queries.</div>
  </div>`;
}

function buildStack() {
  $("#stack").innerHTML = `
    <div class="stk-head"><div><h1>How Argus works</h1>
      <p>From a camera frame to a security officer's alert in under a second, on VMware Cloud Foundation.</p></div></div>
    <div class="arch-wrap">${diagram()}</div>
    <div class="panel tri-how"><h3>How an alarm is triaged <span class="legend">advisory, off the alarm path: the alarm is already on screen</span></h3>
      <div class="tri-steps">${TRIAGE_STEPS.map(([k, t], i) => `<div><b><i>${i + 1}</i>${k}</b><p>${t}</p></div>`).join("")}</div>
      <table class="tbl tri-rules">${TRIAGE_RULES.map(([p, r]) => `<tr><td>${triChip({ priority: p })}</td><td>${r}</td></tr>`).join("")}</table>
      <div class="tri-foot"><span id="tri-measure"></span><button class="btn ghost" id="tri-log">See every decision and its reasons</button></div>
      <p class="note">Up front in the Alarms pane: Urgent, then Review, then alarms not yet triaged; Routine folds below. The officer can agree or disagree with each one, and every look is in the audit trail.</p></div>
    <div class="stk-grid">
      <div class="panel"><h3>AI models</h3>
        <table class="tbl"><tr><th>Job</th><th>Model</th><th>Made by</th><th>Licence</th></tr>
        ${MODELS.map((m) => `<tr><td>${m[0]}</td><td><b>${m[1]}</b></td><td>${m[2]}</td><td>${m[3]}</td></tr>`).join("")}
        </table>
        <p class="note">US-made models first, UK/EU second, never PRC-origin. Open-weight models only, held on site with checksums. *Gemma's licence and the OSNet-AIN weights (trained on a research-only dataset) are flagged for legal review.</p></div>
      <div class="stk-side">
        <div class="panel"><h3>Guardrails</h3>
          <ul class="never"><li>Never recognises faces or identifies anyone</li><li>No watchlist or identity database</li>
            <li>No video, images or questions sent to a cloud service</li><li>AI describes; the security officer decides</li>
            <li>Triage judges the situation, never the person, and never hides or clears an alarm</li></ul></div>
        <div class="panel"><h3>Live record <span class="legend">Greenplum</span></h3>
          <div class="rec" id="rec"></div></div>
      </div>
    </div>`;
  $("#tri-log").onclick = () => { openCam(null, 60); setTimeout(() => document.querySelector(".trilog")?.scrollIntoView({ behavior: "smooth" }), 900); };
  window.addEventListener("resize", fitStack);
}

function fitStack() {
  const wrap = document.querySelector(".arch-wrap"), arch = document.querySelector(".arch");
  if (!wrap || !arch || $("#stack").hidden) return;
  const s = Math.min(1.1, wrap.clientWidth / W);
  arch.style.transform = `scale(${s})`;
  wrap.style.height = `${Math.ceil(H * s)}px`;
}

async function loadStack() {
  try {
    const d = await (await fetch("/api/stack")).json();
    ST.rows = d.rows; ST.agent = d.agent; ST.follow = d.follow; ST.triage = d.triage; ST.clips = d.clips;
    if (ST.lastTriage != null && d.triage?.runs > ST.lastTriage) pulse(["bell", "tri", "llm"]);
    ST.lastTriage = d.triage?.runs ?? null;
    const now = Date.now();
    ST.hist.push([now, d.events_seen]); ST.hist = ST.hist.filter(([t]) => now - t <= 60000);
    if (ST.hist.length > 1) {
      const [t0, e0] = ST.hist[0];
      ST.rate = Math.round(((d.events_seen - e0) * 60000) / Math.max(1, now - t0));
    }
    if (ST.lastEvents != null && d.events_seen > ST.lastEvents) pulse(["zone", "bus", "scdf", "db"]);
    ST.lastEvents = d.events_seen;
  } catch {}
  renderStackLive();
}

function pulse(ids) {
  ids.forEach((id, i) => setTimeout(() => {
    for (const el of [document.querySelector(`.nd[data-step="${id}"]`), document.querySelector(`[data-wire="${id}"]`)]) {
      if (!el) continue;
      el.classList.remove("pulse"); void el.getBoundingClientRect(); el.classList.add("pulse");
    }
  }, i * 260));
}

function renderStackLive() {
  if ($("#stack").hidden) return;
  for (const [k, f] of Object.entries(METRIC)) {
    const b = document.querySelector(`[data-m="${k}"]`); if (b) b.textContent = f();
  }
  const alarm = Object.keys(S.occupied).length > 0;
  for (const k of ["zone", "bell", "op"]) document.querySelector(`.nd[data-step="${k}"]`)?.classList.toggle("alarm", alarm);
  document.querySelector('.nd[data-step="eye"]')?.classList.toggle("busy", inViewNow() > 0);
  const r = ST.rows || {};
  $("#rec").innerHTML = [["zone_events", "zone events"], ["tracks", "people tracked"], ["alarms", "alarms"],
    ["triaged", "alarms triaged"], ["audit", "audit entries"], ["zones", "zones"]]
    .map(([k, l]) => `<div><b>${num(r[k])}</b><span>${l}</span></div>`).join("");
  // measured agreement only; precision is MEASURE until enough alarms are judged
  $("#tri-measure").textContent = r.judged ? `Officer agreed with ${num(r.agreed)} of ${num(r.judged)} triages judged so far (too few to call it a precision yet).`
    : "No triage judged by an officer yet: its precision is not yet measured.";
}

window.stackShow = () => {
  if (!$("#stack").dataset.built) { buildStack(); $("#stack").dataset.built = "1"; }
  requestAnimationFrame(fitStack);
  loadStack();
  clearInterval(ST.timer);
  ST.timer = setInterval(() => { if (!$("#stack").hidden) loadStack(); }, 3000);
};
window.stackLive = renderStackLive;
