// Stack view: the architecture as a project manager would draw it, with live numbers.
// Status words are deliberate: Live = running now, Stand-in = a dev substitute is running, Planned = not built.
"use strict";

const ICON = {
  cam: '<path d="M3 8h11l3-3v14l-3-3H3z"/><circle cx="8.5" cy="12" r="2.4"/>',
  eye: '<path d="M2 12c2.8-4.4 6.2-6.6 10-6.6s7.2 2.2 10 6.6c-2.8 4.4-6.2 6.6-10 6.6S4.8 16.4 2 12z"/><circle cx="12" cy="12" r="3"/>',
  zone: '<path d="M4 6l6-2 9 3-2 11-9 2-5-6z" stroke-dasharray="3 2.5"/><circle cx="11" cy="12" r="1.8"/>',
  bus: '<path d="M3 8h13M3 12h18M3 16h13"/><path d="M17 5l3 3-3 3M19 13l2 3-2 3"/>',
  bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  db: '<ellipse cx="12" cy="6" rx="7" ry="2.6"/><path d="M5 6v12c0 1.4 3.1 2.6 7 2.6s7-1.2 7-2.6V6M5 12c0 1.4 3.1 2.6 7 2.6s7-1.2 7-2.6"/>',
  chat: '<path d="M4 5h16v11H9l-5 4z"/><path d="M8 9.5h8M8 12.5h5"/>',
};

const STEPS = [
  { id: "cam", n: 1, title: "Cameras", what: "Five perimeter cameras stream live video. Any RTSP camera plugs in the same way.",
    tech: ["RTSP / video files", "MEVA test footage"], status: "live", metric: () => [`${S.cameras.filter((c) => c.state === "live").length}/${S.cameras.length || 5}`, "cameras live"] },
  { id: "eye", n: 2, title: "Spot people", what: "An AI vision model finds the people in each frame. An optional CPU prefilter skips frames where nothing moved.",
    tech: ["RF-DETR Medium (US)", "NVIDIA Triton · GPU", "CPU motion prefilter"], status: "live",
    metric: () => [`${avgDet()} ms`, prefilterLabel()] },
  { id: "zone", n: 3, title: "Follow & check zones", what: "Follows each person and checks if they cross a fence line or stay in a protected area.",
    tech: ["Argus vision service", "zones & policies"], status: "live", metric: () => [String(inViewNow()), "people in view now"] },
  { id: "bus", n: 4, title: "Event bus", what: "Each zone event is published once, in order, and kept for replay.",
    tech: ["Tanzu RabbitMQ", "streams"], status: "live", metric: () => [String(ST.rate ?? "—"), "events / min"] },
  { id: "bell", n: 5, title: "Raise the alarm", what: "Turns zone entries into one alarm per camera and alerts the operator in under a second.",
    tech: ["Argus console", "SCDF processor (planned)"], status: "live", metric: () => [String(S.alarms.filter((a) => a.state !== "CLEARED").length), "open alarms"] },
  { id: "db", n: 6, title: "Record & analyse", what: "Every detection, alarm and operator decision is stored for the dashboard and the audit trail.",
    tech: ["Greenplum", "append-only audit"], status: "live", metric: () => [num(ST.rows?.zone_events), "events stored"] },
  { id: "chat", n: 7, title: "Ask in plain English", what: "An on-site language model answers questions using read-only queries. It never identifies anyone.",
    tech: ["Gemma 4 26B (US)", "Ollama · on-prem"], status: "live", metric: () => [String(ST.agent?.questions ?? 0), "questions answered"] },
];

const LAYERS = [
  { name: "Cameras & video", tech: "RTSP · MediaMTX", status: "live", role: "Five simulated cameras loop MEVA research footage; a real RTSP camera was tested beside them. MediaMTX replays footage as camera streams." },
  { name: "AI inference appliance", tech: "NVIDIA Triton · Ollama", status: "standin", role: "Runs the models on a GPU and nothing else. Production target: one NVIDIA A100. Today: the workstation GPU (RTX 5070 Ti)." },
  { name: "Application platform", tech: "Tanzu Platform", status: "standin", role: "Where all Argus logic is meant to run: the vision service and the console. Today they run on the workstation because the foundation can't reach its GPU." },
  { name: "Event bus", tech: "Tanzu RabbitMQ", status: "live", role: "Carries zone events, person summaries, alarm decisions and zone settings between services. Video never goes over the bus." },
  { name: "Stream pipeline", tech: "Tanzu Data Flow (SCDF)", status: "standin", role: "Moves events into the warehouse and will host the alarm and description steps. A local loader stands in until the foundation is reachable." },
  { name: "Hot state", tech: "Tanzu GemFire", status: "planned", role: "Fast store for open alarms and live tracks. Waiting for the GemFire tile; alarms live in the console's memory for now." },
  { name: "Warehouse & analytics", tech: "Greenplum", status: "live", role: "The system of record: detections, people tracked, alarms, zones and every change to them. Feeds the dashboard and the Ask agent." },
  { name: "Long-term archive", tech: "Tanzu Data Lake", status: "planned", role: "Will keep video clips for investigations, read back through Greenplum." },
];

const MODELS = [
  ["Find people in each frame", "RF-DETR Medium", "Roboflow · US", "Apache-2.0", "Triton, GPU", "live"],
  ["Answer questions (Ask)", "Gemma 4 26B", "Google · US", "Gemma terms*", "Ollama, on-prem", "live"],
  ["Describe clothing on an alarm", "Gemma 4 26B (vision)", "Google · US", "Gemma terms*", "Tanzu GenAI proxy", "planned"],
  ["Follow a person across cameras", "OSNet", "QMUL · UK", "MIT", "Triton, GPU", "planned"],
];

const STATUS = { live: "Live", standin: "Dev stand-in", planned: "Planned" };
const ST = { rows: null, agent: null, rate: null, hist: [], lastEvents: null, timer: null };

function avgDet() {
  const d = S.cameras.filter((c) => c.state === "live" && c.detector).map((c) => c.det_ms);
  return d.length ? Math.round(d.reduce((a, b) => a + b, 0) / d.length) : "—";
}
function prefilterLabel() {
  const on = S.cameras.filter((c) => c.state === "live" && c.prefilter?.on);
  if (!on.length) return "per frame · prefilter off";
  const pct = Math.round(on.reduce((a, c) => a + c.prefilter.skipped_pct, 0) / on.length);
  return `per frame · ${pct}% skipped on CPU (${on.length}/${S.cameras.length} cams)`;
}
function inViewNow() { return S.cameras.reduce((n, c) => n + (c.state === "live" ? c.tracks || 0 : 0), 0); }

function buildStack() {
  const icon = (k) => `<svg viewBox="0 0 24 24">${ICON[k]}</svg>`;
  $("#stack").innerHTML = `
    <div class="stk-head">
      <div><h1>How Argus works</h1>
        <p>From a camera frame to an operator alert in under a second. Everything runs on site: no cloud service, no internet.</p></div>
      <div class="stk-legend"><span class="st live">Live</span><span class="st standin">Dev stand-in</span><span class="st planned">Planned</span></div>
    </div>
    <div class="flow" id="flow">
      ${STEPS.map((s, i) => `${i ? `<div class="wire" data-wire="${i}"><i></i></div>` : ""}
        <div class="step" data-step="${s.id}">
          <div class="step-top"><span class="num">${s.n}</span><span class="ic">${icon(s.id)}</span><span class="st ${s.status}">${STATUS[s.status]}</span></div>
          <h3>${s.title}</h3><p>${s.what}</p>
          <div class="metric"><b data-m="${s.id}">—</b><span data-ml="${s.id}"></span></div>
          <div class="tech">${s.tech.map((t) => `<code>${t}</code>`).join("")}</div>
        </div>`).join("")}
      <div class="wire" data-wire="7"><i></i></div>
      <div class="step operator"><div class="step-top"><span class="ic">${icon("bell")}</span></div>
        <h3>Operator</h3><p>Sees the alert, looks at the camera, acknowledges and clears. Decides; the system only describes.</p></div>
    </div>
    <div class="stk-grid">
      <div class="panel"><h3>Platform layers <span class="legend">the Broadcom / Tanzu pieces underneath</span></h3>
        <div class="layers">${LAYERS.map((l) => `<div class="lyr"><div><h4>${l.name} <code>${l.tech}</code></h4><p>${l.role}</p></div>
          <span class="st ${l.status}">${STATUS[l.status]}</span></div>`).join("")}
          <div class="lyr off"><div><h4>Cloud AI services <code>hosted model APIs</code></h4>
            <p>Not in the path. No frame, crop, question or answer leaves the site. Argus has no connection to any hosted service.</p></div>
            <div class="zero"><b>0</b><span>cloud calls</span></div></div>
        </div></div>
      <div class="stk-side">
        <div class="panel"><h3>AI models</h3>
          <table class="tbl"><tr><th>Job</th><th>Model</th><th>Made by</th><th>Licence</th><th></th></tr>
          ${MODELS.map((m) => `<tr><td>${m[0]}</td><td><b>${m[1]}</b><div class="muted" style="font-size:11.5px">${m[4]}</div></td><td>${m[2]}</td><td>${m[3]}</td><td><span class="st ${m[5]}">${STATUS[m[5]]}</span></td></tr>`).join("")}
          </table>
          <p class="note">US-made models first, UK/EU second, never PRC-origin. Open-weight models only, held on site with checksums. *Gemma's licence is flagged for legal review.</p></div>
        <div class="panel"><h3>What Argus never does</h3>
          <ul class="never"><li>Recognise faces or identify anyone</li><li>Keep a watchlist or identity database</li>
            <li>Send video, images or questions to a cloud service</li><li>Let AI decide: it describes, the operator decides</li></ul></div>
        <div class="panel"><h3>Live record <span class="legend">Greenplum</span></h3>
          <div class="rec" id="rec"></div></div>
      </div>
    </div>`;
}

async function loadStack() {
  try {
    const d = await (await fetch("/api/stack")).json();
    ST.rows = d.rows; ST.agent = d.agent;
    const now = Date.now();
    ST.hist.push([now, d.events_seen]); ST.hist = ST.hist.filter(([t]) => now - t <= 60000);
    if (ST.hist.length > 1) {
      const [t0, e0] = ST.hist[0];
      ST.rate = Math.round(((d.events_seen - e0) * 60000) / Math.max(1, now - t0));
    }
    if (ST.lastEvents != null && d.events_seen > ST.lastEvents) pulse(["zone", "bus", "db"]);
    ST.lastEvents = d.events_seen;
  } catch {}
  renderStackLive();
}

function pulse(ids) {
  ids.forEach((id, i) => setTimeout(() => {
    const el = document.querySelector(`[data-step="${id}"]`); if (!el) return;
    el.classList.remove("pulse"); void el.offsetWidth; el.classList.add("pulse");
    const w = document.querySelector(`[data-wire="${STEPS.findIndex((s) => s.id === id)}"]`);
    if (w) { w.classList.remove("flow-on"); void w.offsetWidth; w.classList.add("flow-on"); }
  }, i * 260));
}

function renderStackLive() {
  if ($("#stack").hidden) return;
  for (const s of STEPS) {
    const [v, l] = s.metric();
    const b = document.querySelector(`[data-m="${s.id}"]`); if (b) b.textContent = v;
    const t = document.querySelector(`[data-ml="${s.id}"]`); if (t) t.textContent = l;
  }
  document.querySelector('[data-step="bell"]')?.classList.toggle("alarm", Object.keys(S.occupied).length > 0);
  document.querySelector('[data-step="eye"]')?.classList.toggle("busy", inViewNow() > 0);
  const r = ST.rows || {};
  $("#rec").innerHTML = [["zone_events", "zone events"], ["tracks", "people tracked"], ["alarms", "alarms"],
    ["audit", "audit entries"], ["zones", "zones"], ["policies", "policies"]]
    .map(([k, l]) => `<div><b>${num(r[k])}</b><span>${l}</span></div>`).join("");
}

window.stackShow = () => {
  if (!$("#stack").dataset.built) { buildStack(); $("#stack").dataset.built = "1"; }
  loadStack();
  clearInterval(ST.timer);
  ST.timer = setInterval(() => { if (!$("#stack").hidden) loadStack(); }, 3000);
};
window.stackLive = renderStackLive;
