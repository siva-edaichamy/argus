// Argus dashboard (site summary -> camera drill-down) and the Ask panel. Uses helpers from app.js.
"use strict";

const D = { minutes: +store.get("ag-dash-min", 60) || 60, cam: null, timer: null, thumbs: null, busy: false };
const fmtHM = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
const fmtDayHM = (iso) => new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false });
const secs = (v) => v == null ? "—" : v < 60 ? `${v.toFixed(v < 10 ? 1 : 0)} s` : `${Math.floor(v / 60)} m ${Math.round(v % 60)} s`;
const num = (v) => v == null ? "—" : Number(v).toLocaleString();
const camName = (id) => (S.cameras.find((c) => c.cam === id) || {}).name || id;
const WINDOWS = [60, 360, 1440, 10080];  // the Activity view's window buttons
const snapWindow = (m) => WINDOWS.find((w) => w >= (m || 60)) || WINDOWS.at(-1);
const windowLabel = (m) => (m >= 1440 ? `${m / 1440} d` : `${m / 60} h`).replace(/^1 d$/, "24 h").replace(/^7 d$/, "7 days");

/* ---------- navigation ---------- */
for (const b of $("#dash-window").children) {
  b.onclick = () => { D.minutes = +b.dataset.min; store.set("ag-dash-min", D.minutes); loadDash(); };
}
$("#crumb-site").onclick = (e) => { e.preventDefault(); openCam(null); };

function openCam(cam, minutes) {
  D.cam = cam;
  if (minutes) { D.minutes = snapWindow(minutes); store.set("ag-dash-min", D.minutes); }
  if (currentView !== "dash") setView("dash"); else loadDash();
}

window.dashShow = () => {
  loadDash();
  clearInterval(D.timer);
  D.timer = setInterval(() => { if (!$("#dash").hidden) loadDash(true); }, 15000);
  clearInterval(D.thumbs);
  D.thumbs = setInterval(refreshThumbs, 2000);
};

async function loadDash(quiet) {
  if (D.busy) return;
  for (const b of $("#dash-window").children) b.classList.toggle("on", +b.dataset.min === D.minutes);
  $("#crumb-cam").textContent = D.cam ? `${D.cam.replace("cam", "Cam ")} · ${camName(D.cam)}` : "";
  $("#dash-title").textContent = D.cam ? camName(D.cam) : "Detection summary";
  const body = $("#dash-body");
  if (!quiet) body.innerHTML = `<div class="loading"><span class="thinking"><i></i><i></i><i></i></span> Loading the record…</div>`;
  D.busy = true;
  try {
    const r = await fetch(D.cam ? `/api/dash/camera/${D.cam}?minutes=${D.minutes}` : `/api/dash/summary?minutes=${D.minutes}`);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    const d = await r.json();
    const opened = [...document.querySelectorAll(".trilog details[open]")].map((x) => x.dataset.alarm);
    if (D.cam) renderCam(d); else renderSite(d);
    for (const id of opened) { const x = document.querySelector(`.trilog details[data-alarm="${id}"]`); if (x) x.open = true; }
    $("#dash-updated").textContent = "Updated " + new Date().toLocaleTimeString([], { hour12: false });
  } catch (e) {
    if (!quiet) body.innerHTML = `<div class="loading">Couldn't load the dashboard: ${esc(e.message)}</div>`;
  } finally { D.busy = false; }
}

/* ---------- charts (hand-rolled SVG: nothing to fetch at runtime) ---------- */
function activityChart(tl) {
  const W = 900, H = 220, L = 38, R = 38, T = 14, B = 26;
  const b = tl.bucket_s * 1000, t0 = Math.floor(new Date(tl.window.since) / b) * b, t1 = new Date(tl.window.until).getTime();
  const n = Math.max(1, Math.ceil((t1 - t0) / b));
  const by = new Map(tl.series.map((p) => [Math.floor(new Date(p.t) / b) * b, p]));
  const pts = Array.from({ length: n }, (_, i) => by.get(t0 + i * b) || { zone_entries: 0, people_seen: 0, alarms: 0 });
  const maxE = Math.max(1, ...pts.map((p) => p.zone_entries)), maxS = Math.max(1, ...pts.map((p) => p.people_seen));
  const bw = (W - L - R) / n, y = (v, m) => T + (H - T - B) * (1 - v / m);
  let g = `<line class="axis" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>`;
  for (const f of [0.5, 1]) g += `<line class="axis" x1="${L}" x2="${W - R}" y1="${y(maxE * f, maxE)}" y2="${y(maxE * f, maxE)}" stroke-dasharray="3 4"/>
      <text x="${L - 6}" y="${y(maxE * f, maxE) + 4}" text-anchor="end">${Math.round(maxE * f)}</text>
      <text x="${W - R + 6}" y="${y(maxS * f, maxS) + 4}" fill="var(--seen)">${Math.round(maxS * f)}</text>`;
  pts.forEach((p, i) => {
    const x = L + i * bw, hgt = H - B - y(p.zone_entries, maxE);
    const when = new Date(t0 + i * b);
    g += `<rect class="col" x="${x + bw * 0.12}" y="${y(p.zone_entries, maxE)}" width="${bw * 0.76}" height="${Math.max(0, hgt)}" rx="2">
      <title>${when.toLocaleString([], { hour12: false })}: ${p.zone_entries} zone entries, ${p.people_seen} people seen, ${p.alarms} alarms</title></rect>`;
    if (p.alarms) g += `<circle class="alarm" cx="${x + bw / 2}" cy="${T + 2}" r="${Math.min(7, 3 + p.alarms)}"><title>${p.alarms} alarm(s)</title></circle>`;
  });
  const line = pts.map((p, i) => `${i ? "L" : "M"}${L + i * bw + bw / 2},${y(p.people_seen, maxS)}`).join("");
  if (pts.some((p) => p.people_seen)) g += `<path class="line" d="${line}"/>`;
  const every = Math.ceil(n / 8), fmt = D.minutes > 1440 ? fmtDayHM : fmtHM;
  for (let i = 0; i < n; i += every) g += `<text x="${L + i * bw + bw / 2}" y="${H - 8}" text-anchor="middle">${fmt(new Date(t0 + i * b))}</text>`;
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${g}</svg>`;
}

function sparkline(series, minutes) {
  const b = (minutes <= 60 ? 300 : minutes <= 360 ? 900 : minutes <= 1440 ? 3600 : 21600) * 1000;
  const now = Date.now(), n = Math.max(2, Math.ceil(minutes * 60000 / b)), t0 = Math.floor((now - minutes * 60000) / b) * b;
  const by = new Map((series || []).map((p) => [Math.floor(new Date(p.t) / b) * b, p.n]));
  const v = Array.from({ length: n }, (_, i) => by.get(t0 + i * b) || 0), m = Math.max(1, ...v);
  const pts = v.map((x, i) => [i * 100 / (n - 1), 32 - 28 * x / m]);
  const l = pts.map(([x, y], i) => `${i ? "L" : "M"}${x},${y}`).join("");
  return `<svg class="spark" viewBox="0 0 100 34" preserveAspectRatio="none"><path class="a" d="${l}L100,34L0,34Z"/><path class="l" d="${l}" vector-effect="non-scaling-stroke"/></svg>`;
}

function zonesSvg(cam) {
  return `<svg class="zones" viewBox="0 0 1 1" preserveAspectRatio="none">${zoneMarkup(cam.zones)}</svg>`;
}

function kpi(label, value, note, cls = "") {
  return `<div class="kpi ${cls}"><b>${value}</b><span>${label}</span>${note ? `<small>${note}</small>` : ""}</div>`;
}

function seenNote(w) {
  const rec = w.people_seen_recorded_since;
  return rec && new Date(rec) > new Date(w.since) ? `recorded since ${fmtHM(rec)}` : "";
}

/* ---------- triage log: the agent's decision and its reasons, per alarm, from the audit trail ---------- */
const VERDICT_WORD = { agree: "Officer agreed", disagree: "Officer disagreed" };
function triageLog(t, perCam) {
  const n = t.by_priority, agreed = t.judged ? `officer agreed with ${t.agreed} of ${t.judged} judged` : "none judged by an officer yet";
  const rows = t.alarms.map((x) => {
    const path = x.path.map((p) => triChip({ priority: p })).join(`<span class="muted">→</span>`);
    const live = S.alarms.some((a) => a.alarm_id === x.alarm_id);
    const seen = x.vision_person === "yes" ? `sees a person${x.vision_activity ? `, ${esc(x.vision_activity)}` : ""}`
      : x.vision_person === "no" ? "sees no person" : "unclear whether this is a person";
    return `<details data-alarm="${esc(x.alarm_id)}"><summary>
        <span class="m">${fmtHM(x.raised_at || x.triaged_at)}</span>
        ${perCam ? "" : `<span><span class="cam-id">${x.cam_id.replace("cam", "CAM ")}</span> ${esc(x.cam_name || "")}</span>`}
        <span class="path">${path}</span>
        <span class="why">${esc((x.reasons || [])[0] || x.rule || "")}</span>
        <span class="verdict ${x.verdict || ""}">${x.verdict ? (x.verdict === "agree" ? "✓ agreed" : "✗ disagreed") : ""}</span>
      </summary><div class="body">
        <div><span class="lbl">Zone</span>${esc((x.zones || []).join(", ") || "—")} · ${esc(STATE_LABEL[x.state] || x.state || "")}</div>
        ${x.rule ? `<div><span class="lbl">Decided by</span>the rule: ${esc(x.rule)}</div>` : ""}
        <div class="reasons"><span class="lbl">Reasons</span><ul>${(x.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul></div>
        ${x.look_for ? `<div><span class="lbl">Look for</span>${esc(x.look_for[0].toUpperCase() + x.look_for.slice(1))}</div>` : ""}
        <div><span class="lbl">Vision check</span>${seen}</div>
        <div><span class="lbl">Officer</span>${x.verdict ? `${VERDICT_WORD[x.verdict]} (${esc(x.judged_by || "")})` : "not judged"}</div>
        <div class="tech"><span class="lbl">Technical</span>${x.runs} look${x.runs > 1 ? "s" : ""}, last ${fmtHM(x.triaged_at)} · ${esc(x.model || "")} · ${x.ms != null ? `${(x.ms / 1000).toFixed(1)} s` : "—"} · ${esc(x.alarm_id)}</div>
        ${live ? `<div><button class="btn ghost" data-open="${esc(x.alarm_id)}">Open the alarm</button></div>` : ""}
      </div></details>`;
  }).join("");
  return `<div class="panel trilog${perCam ? " cam" : ""}"><h3>Triage decisions <span class="legend">advisory · a fixed rule decides, the model words the reasons</span></h3>
    <div class="trilog-sum">${t.total} alarm${t.total === 1 ? "" : "s"} triaged in the last ${windowLabel(D.minutes)}:
      ${triChip({ priority: "Urgent" })} ${n.Urgent} ${triChip({ priority: "Review" })} ${n.Review} ${triChip({ priority: "Routine" })} ${n.Routine} · ${agreed}</div>
    ${rows || `<div class="muted" style="font-size:13px">No alarms triaged in this window.</div>`}
    ${t.total > t.alarms.length ? `<p class="note">Showing the latest ${t.alarms.length} of ${t.total}.</p>` : ""}
    <p class="note">One row per alarm, as of its latest look; an arrow shows a priority that changed on a later look. Open a row for the full reasoning.</p></div>`;
}

/* ---------- site summary ---------- */
function renderSite(d) {
  const s = d.summary, t = s.totals, w = s.window;
  const cams = S.cameras.length ? S.cameras : s.cameras.map((c) => ({ cam: c.cam_id, name: c.cam_name, zones: [] }));
  const per = Object.fromEntries(s.cameras.map((c) => [c.cam_id, c]));
  const maxE = Math.max(1, ...s.cameras.map((c) => c.zone_entries));
  $("#dash-body").innerHTML = `
    <div class="kpis">
      ${kpi("People seen", num(t.people_seen), seenNote(w), "blue")}
      ${kpi("Zone entries", num(t.zone_entries), `${num(t.people_in_zones)} people`)}
      ${kpi("Alarms", num(t.alarms), `${num(t.unacknowledged)} unacknowledged`, t.unacknowledged ? "crit" : "")}
      ${kpi("Cleared", num(t.cleared), "closed by a security officer", "ok")}
      ${kpi("Median time to acknowledge", secs(t.median_time_to_ack_s), "alarm raised → officer acknowledges")}
      ${kpi("Median alarm latency", secs(t.median_latency_s), "zone entry → console", "ok")}
    </div>
    <div class="dash-grid">
      <div class="panel chart"><h3>Activity
        <span class="legend"><span><i style="background:var(--dos-gold)"></i>zone entries</span><span><i style="background:var(--seen)"></i>people seen</span><span><i style="background:var(--crit);border-radius:50%"></i>alarms</span></span></h3>
        ${activityChart(d.timeline)}</div>
      <div class="panel"><h3>Zone entries by camera</h3><div class="rank">
        ${cams.map((c) => { const x = per[c.cam] || { zone_entries: 0 }; return `<div class="r" data-cam="${c.cam}">
          <span class="cam-id">${c.cam.replace("cam", "CAM ")}</span>
          <div><div style="font-size:12.5px;margin-bottom:4px">${esc(c.name)}</div><div class="track"><div class="fill" style="width:${100 * x.zone_entries / maxE}%"></div></div></div>
          <span class="n">${num(x.zone_entries)}</span></div>`; }).join("")}
      </div><p class="note">A zone entry is a person whose feet stay inside a protected zone for at least 1 s.</p></div>
    </div>
    ${triageLog(d.triage, false)}
    <div class="camcards">
      ${cams.map((c) => { const x = per[c.cam] || {}; return `<div class="camcard" data-cam="${c.cam}">
        <div class="thumb"><img data-snap="${c.cam}" alt="">${zonesSvg(c)}<span class="state" data-state="${c.cam}">Live</span></div>
        <div class="body">
          <div class="nm"><span class="cam-id">${c.cam.replace("cam", "CAM ")}</span>${esc(c.name)}<span class="mode ${c.mode === "ir" ? "ir" : ""}" style="margin-left:auto">${(c.mode || "").toUpperCase()}</span></div>
          <div class="nums"><div><b>${num(x.people_seen || 0)}</b><span>people seen</span></div>
            <div><b>${num(x.zone_entries || 0)}</b><span>zone entries</span></div>
            <div><b>${num(x.alarms || 0)}</b><span>alarms</span></div></div>
          <div class="nums-k">recorded in the last ${windowLabel(D.minutes)}</div>
          ${sparkline(d.sparklines[c.cam], D.minutes)}
        </div></div>`; }).join("")}
    </div>`;
  refreshThumbs();
  window.dashLive();
}

function refreshThumbs() {
  if ($("#dash").hidden || D.cam) return;
  const t = Date.now();
  for (const img of document.querySelectorAll("[data-snap]")) img.src = `${VISION}/cams/${img.dataset.snap}/snapshot.jpg?t=${t}`;
}

window.dashLive = () => {
  if ($("#dash").hidden) return;
  for (const el of document.querySelectorAll("[data-state]")) {
    const c = S.cameras.find((x) => x.cam === el.dataset.state); if (!c) continue;
    const lit = !!S.occupied[c.cam], seen = c.tracks > 0;
    // the badge is the camera's state right now; the numbers below it are the recorded window
    el.className = "state" + (c.state !== "live" ? " down" : lit ? " alarm" : seen ? " seen" : "");
    el.textContent = c.state !== "live" ? "No signal" : lit ? "Now: zone occupied" : seen ? `Now: ${c.tracks} in view` : "Live";
  }
  const t = $("#drill-tile"), c = t && S.cameras.find((x) => x.cam === D.cam);
  if (t && c) tileState(t, c);
};

/* ---------- camera drill-down ---------- */
function renderCam(d) {
  const cam = S.cameras.find((c) => c.cam === D.cam);
  const x = d.summary.cameras[0] || {}, w = d.summary.window;
  const maxBand = Math.max(1, ...d.sizes.map((b) => b.people));
  const keepTile = $("#drill-tile");
  $("#dash-body").innerHTML = `
    <div class="drill">
      <div id="drill-tile-slot"></div>
      <div class="drill-side">
        <div class="kpis">
          ${kpi("People seen", num(x.people_seen || 0), seenNote(w), "blue")}
          ${kpi("Zone entries", num(x.zone_entries || 0), `${num(x.people_in_zones || 0)} people`)}
          ${kpi("Alarms", num(x.alarms || 0), `${num(x.unacknowledged || 0)} unacknowledged`, x.unacknowledged ? "crit" : "")}
          ${kpi("Median time visible", secs(x.median_visible_s), "per person tracked")}
          ${kpi("Median time to ack", secs(x.median_time_to_ack_s))}
          ${kpi("Last zone entry", x.last_entry ? fmtHM(x.last_entry) : "—")}
        </div>
        <div class="panel"><h3>Protected zones</h3>
          <table class="tbl"><tr><th>Zone</th><th>Entries</th><th>People</th><th class="opt">Last</th><th class="opt">Median size</th></tr>
          ${d.zones.map((z) => `<tr><td>${esc(z.zone_name)}</td><td class="m">${num(z.entries)}</td><td class="m">${num(z.people)}</td>
            <td class="m opt">${fmtHM(z.last_entry)}</td><td class="m opt">${z.median_height_px} px</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No zone entries in this window.</td></tr>`}
          </table></div>
        <div class="panel"><h3>How big people appear <span class="legend">a proxy for distance</span></h3>
          <div class="rank">${d.sizes.map((b) => `<div class="r" style="grid-template-columns:110px 1fr 40px;cursor:default"><span style="font-size:12.5px">${esc(b.band)}</span>
            <div class="track"><div class="fill" style="width:${100 * b.people / maxBand}%;background:var(--seen)"></div></div><span class="n">${b.people}</span></div>`).join("")
            || `<span class="muted" style="font-size:13px">No tracks recorded in this window.</span>`}</div></div>
      </div>
    </div>
    <div class="panel chart" style="margin-bottom:14px"><h3>Activity on this camera
      <span class="legend"><span><i style="background:var(--dos-gold)"></i>zone entries</span><span><i style="background:var(--seen)"></i>people seen</span><span><i style="background:var(--crit);border-radius:50%"></i>alarms</span></span></h3>
      ${activityChart(d.timeline)}</div>
    <div class="dash-grid" style="grid-template-columns:1fr 1fr">
      <div class="panel"><h3>Alarms</h3><table class="tbl"><tr><th>Raised</th><th>State</th><th>Zone</th><th>People</th><th>To ack</th></tr>
        ${d.alarms.map((a) => `<tr><td class="m">${fmtHM(a.raised_at)}</td><td><span class="pill ${a.state}">${STATE_LABEL[a.state] || a.state}</span></td>
          <td>${esc((a.zones || []).join(", "))}</td><td class="m">${a.people ?? "—"}</td><td class="m">${secs(a.time_to_ack_s)}</td></tr>`).join("")
          || `<tr><td colspan="5" class="muted">No alarms in this window.</td></tr>`}</table></div>
      <div class="panel"><h3>Recent zone entries</h3><table class="tbl"><tr><th>Time</th><th>Zone</th><th class="opt">Track</th><th class="opt">Size</th><th class="opt">Conf.</th></tr>
        ${d.entries.map((e) => `<tr><td class="m">${new Date(e.observed_at).toLocaleTimeString([], { hour12: false })}</td><td>${esc(e.zone_name)}</td>
          <td class="m opt">${esc(e.track_id.split("-").pop())}</td><td class="m opt">${e.box_h_px} px</td><td class="m opt">${e.score.toFixed(2)}</td></tr>`).join("")
          || `<tr><td colspan="5" class="muted">No zone entries in this window.</td></tr>`}</table>
        <p class="note">Track numbers are anonymous and only meaningful within this camera.</p></div>
    </div>
    ${triageLog(d.triage, true)}`;
  const slot = $("#drill-tile-slot");
  if (keepTile && keepTile.dataset.cam === D.cam) slot.replaceWith(keepTile); // keep the live stream across refreshes
  else if (cam) { const t = makeTile(cam, true); t.id = "drill-tile"; slot.replaceWith(t); }
  window.dashLive();
}

document.addEventListener("click", (e) => {
  const c = e.target.closest("#dash [data-cam]");
  if (c && !e.target.closest("#drill-tile")) openCam(c.dataset.cam);
});

/* ---------- Ask ---------- */
const askLog = $("#ask-log"), askHist = [];
$("#ask-open").onclick = () => { $("#ask").hidden = false; $("#ask-input").focus(); };
// The header bar: ask from any view; the answer opens in the drawer. "/" jumps to it.
$("#askbar").onsubmit = (e) => {
  e.preventDefault();
  const q = $("#askbar-input").value.trim(); if (!q) return;
  $("#askbar-input").value = ""; $("#askbar-input").blur();
  $("#ask").hidden = false; sendAsk(q);
};
document.addEventListener("keydown", (e) => {
  if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest("input, textarea, select, [contenteditable]")) return;
  e.preventDefault(); $("#askbar-input").focus();
});
$("#ask-close").onclick = () => { $("#ask").hidden = true; };
for (const b of $("#ask-sugg").children) b.onclick = () => sendAsk(b.textContent);
$("#ask-form").onsubmit = (e) => { e.preventDefault(); const q = $("#ask-input").value.trim(); if (q) sendAsk(q); };
fetch("/api/ask/config").then((r) => r.json()).then((c) => {
  if (!c.enabled) {
    $("#ask-open").disabled = true; $("#ask-open").title = "Ask is unavailable right now";
    $("#askbar-input").disabled = true; $("#askbar-input").placeholder = "Ask is unavailable right now";
  }
}).catch(() => {});

function md(text) {
  const lines = esc(text).split(/\n/);
  let out = "", list = false;
  for (const raw of lines) {
    const l = raw.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/\b(cam[1-9])\b/g, '<span class="camref" data-camref="$1">$1</span>');
    const li = l.match(/^\s*[*\-•]\s+(.*)/);
    if (li) { if (!list) { out += "<ul>"; list = true; } out += `<li>${li[1]}</li>`; continue; }
    if (list) { out += "</ul>"; list = false; }
    if (l.trim()) out += `<p>${l}</p>`;
  }
  return out + (list ? "</ul>" : "");
}

// What each read-only tool looked at, in the officer's words (the tool ids stay in the tooltip).
const SOURCE = { live_status: "Live camera status", detection_summary: "Detection totals", activity_timeline: "Activity over time",
  zone_activity: "Zone activity", list_alarms: "Alarm record", list_handoffs: "Possible handoffs" };
const STATE_WORD = { NEW: "new", ACKNOWLEDGED: "acknowledged", CLEARED: "cleared" };
function stepLabel(s) {
  const a = s.args || {}, w = a.window_minutes;
  const bits = [a.cam_id, w && (w >= 60 ? `last ${+(w / 60).toFixed(1)} h` : `last ${w} min`), STATE_WORD[a.state]].filter(Boolean);
  return `${SOURCE[s.tool] || s.tool}${bits.length ? " · " + bits.join(" · ") : ""}`;
}
// Ways to check an answer against the console: the alarm queue, or the Activity view at the window it read.
function verifyLinks(steps) {
  const out = new Map();
  for (const s of steps) {
    const a = s.args || {}, cam = a.cam_id || "", w = snapWindow(a.window_minutes);
    if (s.tool === "live_status") out.set("live", `<a data-go="live">View open alarms</a>`);
    else if (s.tool === "list_alarms") out.set(`al:${cam}:${w}`, cam
      ? `<a data-go="dash" data-cam="${esc(cam)}" data-min="${w}">View these alarms · ${esc(cam)}, last ${windowLabel(w)}</a>`
      : `<a data-go="alarms">View these alarms</a>`);
    else if (a.window_minutes) out.set(`win:${cam}:${w}`,
      `<a data-go="dash" data-cam="${esc(cam)}" data-min="${w}">Open ${cam ? esc(cam) : "all cameras"} · last ${windowLabel(w)}</a>`);
  }
  return [...out.values()].slice(0, 3).join("");
}

async function sendAsk(q) {
  $("#ask-input").value = "";
  $("#ask-sugg")?.remove();
  askLog.appendChild(h("div", "msg user", esc(q)));
  const bot = askLog.appendChild(h("div", "msg bot", `<span class="thinking"><i></i><i></i><i></i></span> <span class="muted">Checking the recorded detections…</span>`));
  askLog.scrollTop = askLog.scrollHeight;
  $("#ask-input").disabled = true;
  try {
    const r = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, history: askHist, tz_offset_min: new Date().getTimezoneOffset() }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    const d = await r.json();
    const links = verifyLinks(d.steps);
    bot.innerHTML = md(d.answer) + `<div class="ask-verify"><span class="when">Answered ${fmtTime(d.at || new Date().toISOString())}</span>${links}</div>
      ${d.steps.length ? `<div class="steps"><span class="k">Checked</span>${d.steps.map((s) => `<span title="${esc(s.tool)} · ${s.ms} ms">${esc(stepLabel(s))}</span>`).join("")}
        <em title="time to answer">${(d.ms / 1000).toFixed(1)} s</em></div>` : ""}`;
    askHist.push({ role: "user", content: q }, { role: "assistant", content: d.answer });
  } catch (e) {
    bot.classList.add("err");
    bot.textContent = `Couldn't answer: ${e.message}`;
  } finally {
    $("#ask-input").disabled = false; $("#ask-input").focus();
    askLog.scrollTop = askLog.scrollHeight;
  }
}

askLog.addEventListener("click", (e) => {
  const c = e.target.closest("[data-camref]");
  if (c) openCam(c.dataset.camref);
  const g = e.target.closest("[data-go]");
  if (!g) return;
  if (g.dataset.go === "dash") openCam(g.dataset.cam || null, +g.dataset.min);
  else {  // the alarm queue on Live; the cleared list too when the answer was about past alarms
    setView("console");
    if (g.dataset.go === "alarms") $(".history").open = true;
    $(".queue").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  if (matchMedia("(max-width: 860px)").matches) $("#ask").hidden = true;  // the drawer covers the page there
});

/* ---------- shift briefing (right pane) ---------- */
// Ask writes it on the server, only while someone is looking; this card just shows the latest one.
let briefTimer = null, briefLast = null, briefAsked = 0;
const ago = (iso) => { const m = Math.floor((Date.now() - new Date(iso)) / 60000); return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.floor(m / 60)} h ${m % 60} min ago`; };
function briefAge() {  // ticks between polls so the age never freezes
  const d = briefLast, el = $("#brief-at");
  if (!d || d.busy) return;
  const at = d.facts_at || d.at;
  if (!at) { el.textContent = ""; return; }
  const until = new Date(at), from = new Date(until - (d.window_min || 60) * 60000);
  // Out of date when it is old, or when the live alarms it quotes have changed since it was written.
  const open = S.alarms.filter((a) => a.state !== "CLEARED"), needNow = open.filter((a) => !isRoutine(a)).length;
  const moved = d.facts && (d.facts.alarms_open_now !== open.length
    || (d.facts.alarms_needing_review_now && d.facts.alarms_needing_review_now.length !== needNow));
  const stale = moved || (Date.now() - until) / 1000 > (d.every_s || 300) + 60;
  if (moved && Date.now() - briefAsked > 60000) {  // ask for a new one, at most once a minute
    briefAsked = Date.now();
    fetch("/api/briefing/refresh", { method: "POST" }).then(() => setTimeout(loadBrief, 1500)).catch(() => {});
  }
  $("#brief").classList.toggle("stale", stale);
  el.textContent = `${fmtTime(from.toISOString()).slice(0, 5)}–${fmtTime(at).slice(0, 5)} · ${ago(at)}${stale ? " · out of date" : ""}`;
  el.title = "The hour this briefing covers, and how long ago it was written. Live alarms are in the list above.";
}
setInterval(briefAge, 15000);
// The last hour as four numbers, from the facts the code computed (never from the model's words).
function briefTiles(f) {
  const lh = f.last_hour || {}, busy = f.busiest_camera_last_hour;
  const hand = (f.possible_handoffs_last_hour || []).reduce((n, x) => n + (x.count || 0), 0);
  const cam = busy ? busy.camera.split(" ")[0] : null;
  const tile = (v, label, ref, tip) => `<button class="bt" data-briefref="${ref}" title="${esc(tip)}"><b>${v ?? "—"}</b><span>${label}</span></button>`;
  const off = f.cameras_not_live || [];
  return `<div class="brief-tiles">
    ${tile(num(lh.alarms_raised), "alarms raised", "", "Alarms raised in the last hour: open Activity")}
    ${tile(num(lh.zone_entries), "zone entries", "", "People entering a zone in the last hour: open Activity")}
    ${tile(busy ? esc(cam.replace("cam", "Cam ")) : "—", busy ? `busiest · ${num(busy.zone_entries)} entries` : "busiest camera", cam || "", busy ? `${busy.camera}: open its activity` : "No zone entries in the last hour")}
    ${tile(num(hand), "possible handoffs", "", "People possibly followed between cameras in the last hour: open Activity")}
  </div>${off.length ? `<p class="hedge">Not live: ${off.map(esc).join(", ")}</p>` : ""}`;
}
async function loadBrief() {
  clearTimeout(briefTimer);
  let d = null;
  try { d = await (await fetch("/api/briefing")).json(); } catch { /* console restarting: try again later */ }
  const card = $("#brief");
  if (d && d.enabled) {
    card.hidden = false;
    card.classList.toggle("busy", !!d.busy);
    briefLast = d;
    if (d.busy) $("#brief-at").textContent = "updating…"; else briefAge();
    // Metrics first, the written summary one level down (user, 2026-10-29: the card was too busy). Each tile
    // opens Activity on what it counts. A fold that was open stays open across polls.
    const wasOpen = $("#brief-body details")?.open;
    const sum = d.text ? md(d.text) : d.error ? "" : `<p class="muted"><span class="thinking"><i></i><i></i><i></i></span> Reading the last hour…</p>`;
    $("#brief-body").innerHTML = (d.facts ? briefTiles(d.facts) : "")
      + (d.error ? `<p class="hedge">${esc(d.error)}${d.text ? " Showing the last briefing." : ""}</p>` : "")
      + (sum ? (d.facts ? `<details class="brief-sum"${wasOpen ? " open" : ""}><summary>Summary</summary>${sum}</details>` : sum) : "");
  } else if (d) card.hidden = true;
  briefTimer = setTimeout(loadBrief, d && d.busy ? 4000 : 30000);
}
$("#brief-refresh").onclick = async () => {
  $("#brief").classList.add("busy"); $("#brief-at").textContent = "writing…";
  await fetch("/api/briefing/refresh", { method: "POST" }).catch(() => {});
  setTimeout(loadBrief, 1500);
};
$("#brief-more").onclick = () => { $("#askbar-input").focus(); };
$("#brief-body").addEventListener("click", (e) => {
  const c = e.target.closest("[data-camref]"); if (c) { openCam(c.dataset.camref); return; }
  const t = e.target.closest("[data-briefref]"); if (t) openCam(t.dataset.briefref || null, 60);
});
loadBrief();
