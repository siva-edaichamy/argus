// Argus operations centre: every site, read from the hub's record (Greenplum). No build step, no libraries.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const SITE_COLOURS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"];
const PRIO_COLOURS = { Urgent: "var(--crit)", Review: "var(--warn)", Routine: "var(--ink-3)" };
let view = "fleet", hours = 24, sites = [];

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

function ago(s) {
  if (s == null) return "never";
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
const dur = (s) => (s == null ? "—" : s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);
const time = (iso) => (iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
const siteName = (id) => sites.find((s) => s.site_id === id)?.name || id;

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.t);
  toast.t = setTimeout(() => (t.hidden = true), 3500);
}

// ---------------------------------------------------------------- fleet

function linkClass(s) {
  if (s.link === "up") return "";
  return s.link === "out of contact" ? "lost" : "down";
}

function linkText(s) {
  if (s.link === "up") return "Link up";
  if (s.link === "out of contact") return `Out of contact · last heard ${ago(s.age_s)}`;
  const d = s.detail?.down_for_s;
  return `Link down${d ? ` for ${dur(d)}` : ""}`;
}

function siteCard(s) {
  const behind = !s.current;
  const url = s.detail?.console_url;
  return `<article class="site ${linkClass(s)} ${s.kind === "simulated" ? "sim" : ""}">
    <div class="site-head"><span class="site-name">${esc(s.name)}</span>
      <span class="tag ${s.kind === "real" ? "real" : ""}">${s.kind === "real" ? "MEVA footage" : "simulated"}</span></div>
    <div class="link"><span class="dot"></span>${esc(linkText(s))}</div>
    <div class="kv">
      <div><span>Cameras live</span><b>${s.cameras_live ?? "—"} / ${s.cameras_total ?? "—"}</b></div>
      <div class="${s.open_alarms ? "alarm" : ""}"><span>Open alarms</span><b>${s.open_alarms}${s.unacked ? ` · ${s.unacked} new` : ""}</b></div>
      <div><span>Waiting to send</span><b>${s.backlog ?? 0}</b></div>
      <div><span>Alarms, 24 h</span><b>${s.alarms_24h}</b></div>
    </div>
    <div class="site-foot">
      <span>${esc(s.region || "")} · ${esc(s.ring)} ring · <span class="ver ${behind ? "behind" : ""}" title="${behind ? `ring release: ${esc(s.desired_version)}` : "on its ring's release"}">${esc(s.version || "?")}${behind ? ` → ${esc(s.desired_version)}` : ""}</span></span>
      ${url ? `<a href="${esc(url)}" target="_blank" rel="noopener">Site console ↗</a>` : ""}
    </div>
  </article>`;
}

async function loadSites() {
  const d = await api("/api/hub/sites");
  sites = d.sites;
  const inContact = sites.filter((s) => s.link === "up").length;
  const open = sites.reduce((n, s) => n + s.open_alarms, 0);
  const unacked = sites.reduce((n, s) => n + s.unacked, 0);
  const behind = sites.filter((s) => !s.current).length;
  $("#pills").innerHTML =
    `<span class="pill ${inContact === sites.length ? "ok" : "warn"}" title="Sites whose link is up now">${inContact} of ${sites.length} sites linked</span>` +
    `<span class="pill ${unacked ? "crit" : open ? "warn" : "ok"}" title="Alarms not yet cleared at any site, as last reported">${open} open alarm${open === 1 ? "" : "s"}${unacked ? ` · ${unacked} new` : ""}</span>` +
    (behind ? `<span class="pill warn" title="Sites not yet on their ring's release">${behind} updating</span>` : "");
  if (view === "fleet") {
    $("#site-grid").innerHTML = sites.length ? sites.map(siteCard).join("")
      : `<div class="empty">No site has reported yet. Start one with <code>python site/run_site.py start</code>.</div>`;
  }
}

// ---------------------------------------------------------------- alarms

async function loadAlarms() {
  const d = await api("/api/hub/alarms?hours=24");
  const openOnly = $("#open-only").checked;
  const rows = d.alarms.filter((a) => !openOnly || a.open);
  $("#alarm-note").textContent = openOnly ? "Open alarms at every site, as each last reported" : "Every alarm in the last 24 h";
  $("#alarm-table").innerHTML = `<tr><th>Site</th><th>Camera</th><th class="opt">Zone</th><th>Raised</th><th>State</th>
      <th>Priority</th><th class="opt">Acknowledged after</th></tr>` +
    (rows.length ? rows.map((a) => `<tr>
      <td>${esc(a.site_name)}</td><td>${esc(a.cam_name || a.cam_id)}</td><td class="opt">${esc((a.zones || []).join(", "))}</td>
      <td>${time(a.raised_at)}</td><td><span class="state ${esc(a.state)}">${esc(a.state)}</span></td>
      <td><span class="prio ${esc(a.priority || "")}">${esc(a.priority || "not triaged")}</span></td>
      <td class="opt num">${a.acked_at ? dur((new Date(a.acked_at) - new Date(a.raised_at)) / 1000) : "—"}</td></tr>`).join("")
      : `<tr><td colspan="7" class="empty">${openOnly ? "No open alarms at any site." : "No alarms in the last 24 h."}</td></tr>`);
}

// ---------------------------------------------------------------- metrics

function hourlyChart(perHour) {
  const siteIds = [...new Set(perHour.map((r) => r.site_id))];
  if (!siteIds.length) return `<div class="empty">No alarms in this window.</div>`;
  const now = Date.now(), start = now - hours * 3600e3;
  const step = hours > 48 ? 24 : 1; // a week shows days
  const nb = Math.ceil(hours / step);
  const bins = Array.from({ length: nb }, () => ({}));
  for (const r of perHour) {
    const i = Math.floor((new Date(r.hour) - start) / (step * 3600e3));
    if (i >= 0 && i < nb) bins[i][r.site_id] = (bins[i][r.site_id] || 0) + r.alarms;
  }
  const max = Math.max(1, ...bins.map((b) => Object.values(b).reduce((a, c) => a + c, 0)));
  const W = 800, H = 160, pad = 26, bw = (W - pad) / nb;
  let bars = "";
  bins.forEach((b, i) => {
    let y = H;
    siteIds.forEach((id, k) => {
      const h = ((b[id] || 0) / max) * (H - 14);
      if (h) { y -= h; bars += `<rect x="${pad + i * bw + 1}" y="${y}" width="${Math.max(1, bw - 2)}" height="${h}" fill="${SITE_COLOURS[k % 4]}"><title>${esc(siteName(id))}: ${b[id]}</title></rect>`; }
    });
  });
  return `<svg class="hourly" viewBox="0 0 ${W} ${H + 18}" preserveAspectRatio="none" role="img" aria-label="Alarms per ${step === 24 ? "day" : "hour"} by site">
      <line x1="${pad}" x2="${W}" y1="${H}" y2="${H}"/><text x="0" y="12">${max}</text><text x="0" y="${H}">0</text>
      ${bars}<text x="${pad}" y="${H + 14}">${step === 24 ? `${hours / 24} days ago` : `${hours} h ago`}</text>
      <text x="${W - 30}" y="${H + 14}">now</text></svg>
    <div class="legend">${siteIds.map((id, k) => `<span><i style="background:${SITE_COLOURS[k % 4]}"></i>${esc(siteName(id))}</span>`).join("")}</div>`;
}

function barRows(items) {
  return `<div class="bars">${items.map((it) => `<div class="barrow"><span>${esc(it.label)}</span>
      <span class="track">${it.parts.map((p) => `<i style="width:${p.pct}%;background:${p.colour}" title="${esc(p.title)}"></i>`).join("")}</span>
      <span class="v">${esc(it.value)}</span></div>`).join("")}</div>`;
}

async function loadMetrics() {
  const d = await api(`/api/hub/metrics?hours=${hours}`);
  $("#m-hourly").innerHTML = hourlyChart(d.per_hour);
  $("#m-response").innerHTML = `<tr><th>Site</th><th class="num">Alarms</th><th class="num">Acknowledged</th>
      <th class="num">Median to acknowledge</th><th class="num opt">Median to clear</th></tr>` +
    (d.response.length ? d.response.map((r) => `<tr><td>${esc(siteName(r.site_id))}</td><td class="num">${r.alarms}</td>
      <td class="num">${r.acked}</td><td class="num">${dur(r.ack_median_s)}</td><td class="num opt">${dur(r.clear_median_s)}</td></tr>`).join("")
      : `<tr><td colspan="5" class="empty">No alarms in this window.</td></tr>`);
  const tri = {};
  for (const r of d.triage) (tri[r.site_id] ||= {})[r.priority || "?"] = r.n;
  const triItems = Object.entries(tri).map(([id, m]) => {
    const total = Object.values(m).reduce((a, c) => a + c, 0);
    return { label: siteName(id), value: `${total}`,
      parts: ["Urgent", "Review", "Routine"].filter((p) => m[p]).map((p) => ({ pct: (m[p] / total) * 100, colour: PRIO_COLOURS[p], title: `${p}: ${m[p]}` })) };
  });
  $("#m-triage").innerHTML = triItems.length ? barRows(triItems) +
    `<div class="legend">${Object.entries(PRIO_COLOURS).map(([p, c]) => `<span><i style="background:${c}"></i>${p}</span>`).join("")}</div>`
    : `<div class="empty">No triaged alarms in this window.</div>`;
  const up = d.uptime.map((u) => ({ id: u.site_id, pct: Math.min(100, (u.heard / u.minutes) * 100) }))
    .sort((a, b) => a.pct - b.pct);
  $("#m-uptime").innerHTML = up.length ? barRows(up.map((u) => ({ label: siteName(u.id), value: `${u.pct.toFixed(1)}%`,
    parts: [{ pct: u.pct, colour: u.pct >= 99 ? "var(--ok)" : u.pct >= 90 ? "var(--warn)" : "var(--crit)", title: `${u.pct.toFixed(1)}%` }] })))
    : `<div class="empty">No heartbeats in this window.</div>`;
}

// ---------------------------------------------------------------- management

async function loadManage() {
  const [f] = await Promise.all([api("/api/hub/fleet"), loadSites()]);
  $("#versions").innerHTML = f.versions.map((v) => `<option value="${esc(v)}">`).join("");
  $("#rings").innerHTML = `<tr><th>Ring</th><th>Release</th><th></th><th class="opt">Sites</th></tr>` + f.rings.map((r, i) => {
    const members = sites.filter((s) => s.ring === r.ring);
    const on = members.filter((s) => r.desired_version && s.version === r.desired_version).length;
    return `<tr data-ring="${esc(r.ring)}"><td><b>${esc(r.ring)}</b></td>
      <td><input list="versions" value="${esc(r.desired_version || "")}" placeholder="none set" aria-label="${esc(r.ring)} release">
        <button class="btn" data-act="set">Set</button></td>
      <td>${i < f.rings.length - 1 ? `<button class="btn" data-act="promote" ${r.desired_version ? "" : "disabled"} title="Give ${esc(f.rings[i + 1].ring)} this release">Promote →</button>` : ""}</td>
      <td class="opt">${!members.length ? "no sites" : !r.desired_version ? `${members.length} sites, no release set`
        : `${on} of ${members.length} on it`}</td></tr>`;
  }).join("");
  $("#audit").innerHTML = `<tr><th>When</th><th>Change</th><th class="opt">By</th></tr>` + (f.audit.length ? f.audit.map((a) => {
    const d = a.detail || {};
    const what = a.action === "release" ? `${a.target}: release ${d.from || "none"} → ${d.to || "none"}`
      : `${siteName(a.target)}: ${d.ring} ring, ${d.bandwidth_kbps ? `${d.bandwidth_kbps} kbit/s cap` : "no bandwidth cap"}`;
    return `<tr><td>${time(a.at)}</td><td>${esc(what)}</td><td class="opt">${esc(a.actor)}</td></tr>`;
  }).join("") : `<tr><td colspan="3" class="empty">No changes yet.</td></tr>`);
  $("#site-settings").innerHTML = `<tr><th>Site</th><th>Ring</th><th>Uplink cap (kbit/s)</th><th>Runs</th><th></th></tr>` +
    sites.map((s) => `<tr data-site="${esc(s.site_id)}"><td>${esc(s.name)} <span class="tag ${s.kind === "real" ? "real" : ""}">${s.kind}</span></td>
      <td><select aria-label="ring">${["canary", "early", "broad"].map((r) => `<option ${r === s.ring ? "selected" : ""}>${r}</option>`).join("")}</select></td>
      <td><input type="number" min="8" step="8" placeholder="no cap" value="${s.bandwidth_kbps ?? ""}" aria-label="bandwidth cap"></td>
      <td><span class="ver ${s.current ? "" : "behind"}">${esc(s.version || "?")}${s.current ? "" : ` → ${esc(s.desired_version)}`}</span></td>
      <td><button class="btn" data-act="save">Save</button></td></tr>`).join("");
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const tr = b.closest("tr");
  try {
    if (b.dataset.act === "set") {
      await api(`/api/hub/rings/${tr.dataset.ring}`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ desired_version: $("input", tr).value }) });
      toast(`${tr.dataset.ring}: release set; its sites pick it up when their link allows`);
    } else if (b.dataset.act === "promote") {
      await api(`/api/hub/rings/${tr.dataset.ring}/promote`, { method: "POST" });
      toast(`Promoted from ${tr.dataset.ring}`);
    } else if (b.dataset.act === "save") {
      await api(`/api/hub/sites/${tr.dataset.site}`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ring: $("select", tr).value, bandwidth_kbps: $("input", tr).value || null }) });
      toast(`${siteName(tr.dataset.site)}: settings saved`);
    }
    await loadManage();
  } catch (err) {
    toast(err.message);
  }
});

// ---------------------------------------------------------------- shell

const LOADERS = { fleet: loadSites, alarms: () => Promise.all([loadSites(), loadAlarms()]), metrics: () => Promise.all([loadSites(), loadMetrics()]), manage: loadManage };

function show(v) {
  view = v;
  document.querySelectorAll(".view").forEach((s) => (s.hidden = s.id !== v));
  document.querySelectorAll(".bar .seg button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  try { localStorage.setItem("hub.view", v); } catch { /* private window */ }
  refresh();
}

async function refresh() {
  try {
    await LOADERS[view]();
  } catch (err) {
    toast(`The hub record is unavailable: ${err.message}`);
  }
}

document.querySelectorAll(".bar .seg button").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
document.querySelectorAll("#window button").forEach((b) => b.addEventListener("click", () => {
  hours = +b.dataset.h;
  document.querySelectorAll("#window button").forEach((x) => x.classList.toggle("on", x === b));
  loadMetrics();
}));
$("#window button[data-h='24']").classList.add("on");
$("#open-only").addEventListener("change", loadAlarms);

let saved = "fleet";
try { saved = localStorage.getItem("hub.view") || "fleet"; } catch { /* private window */ }
show(LOADERS[saved] ? saved : "fleet");
// Management holds unsaved edits in its inputs, so it refreshes only after a change, never on a timer.
setInterval(() => { if (view !== "manage") refresh(); }, 5000);
