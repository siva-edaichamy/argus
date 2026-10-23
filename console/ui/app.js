// Argus console. No framework, no network beyond ag-console and ag-vision.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const h = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (iso) => new Date(iso).toLocaleTimeString([], { hour12: false });
const since = (iso) => { const s = Math.max(0, (Date.now() - new Date(iso)) / 1000); return s < 60 ? `${s.toFixed(0)} s` : `${Math.floor(s / 60)} m ${Math.floor(s % 60)} s`; };
const store = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };

let VISION = "/api";  // camera frames come through the console (see /api/config)
let S = { cameras: [], alarms: [], occupied: {}, system: {} };
let firstState = true;
const known = new Set();     // alarm ids already announced
const tiles = new Map();     // cam_id -> tile element
const seenAt = {};           // cam_id -> {at, n}: last time anyone was in view
let modalAlarm = null, modalCam = null;

/* ---------- theme, sound, clock ---------- */
const root = document.documentElement;
root.dataset.theme = store.get("ag-theme", "dark");
$("#btn-theme").onclick = () => { root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark"; store.set("ag-theme", root.dataset.theme); };

let currentView = "console";
function setView(v) {
  v = { wall: "console", split: "grid" }[v] || v;  // names before 2026-10-23
  currentView = v;
  const dashOn = v === "dash", zedOn = v === "zones", stackOn = v === "stack";
  $(".layout").hidden = dashOn || zedOn || stackOn;
  $("#dash").hidden = !dashOn;
  $("#zed").hidden = !zedOn;
  $("#stack").hidden = !stackOn;
  $(".layout").classList.toggle("grid", v === "grid");
  for (const k of ["console", "grid", "dash", "zones", "stack"]) $(`#view-${k}`).classList.toggle("on", v === k);
  pauseWall(dashOn || zedOn || stackOn);
  if (zedOn && window.zedShow) window.zedShow();
  if (stackOn && window.stackShow) window.stackShow();
  if (S.cameras.length) layoutTiles();
  if (dashOn && window.dashShow) window.dashShow();
  if (v === "console") loadSum();
  store.set("ag-view", v);
}
// Live video: each tile pulls the newest frame in a loop, one request in flight, instead of holding an
// MJPEG stream open. Browsers allow ~6 connections per host, so with 7+ cameras one stream would never
// start. The wall pauses on the views that don't show it.
// 10 fps on this machine; 3 fps for anyone viewing through a tunnel or route, where a full wall at 10 fps
// is 5-7 MB/s per viewer.
const FRAME_MS = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname) ? 100 : 333;
const feeds = new WeakMap();
let wallPaused = false;
function feed(img, cam, always = false) {  // always: a pop-up or drill-down tile, which plays while the wall is paused
  const f = feeds.get(img) || { on: false };
  f.cam = cam; f.always = always; feeds.set(img, f);
  if (f.on) return;
  f.on = true;
  const next = async () => {
    if ((wallPaused && !f.always) || !img.isConnected) { f.on = false; return; }
    const t0 = performance.now();
    try {
      // the header skips ngrok's browser-warning page on shared links; harmless anywhere else
      const r = await fetch(`${VISION}/cams/${f.cam}/snapshot.jpg`, { cache: "no-store", headers: { "ngrok-skip-browser-warning": "1" } });
      if (r.ok) {
        const old = img.src;
        img.src = URL.createObjectURL(await r.blob());
        if (old.startsWith("blob:")) setTimeout(() => URL.revokeObjectURL(old), 1000);
      }
    } catch {}
    setTimeout(next, Math.max(0, FRAME_MS - (performance.now() - t0)));
  };
  next();
}
function pauseWall(paused) {
  wallPaused = paused;
  if (!paused) for (const [cam, t] of tiles) feed($("img", t), cam);
}
$("#view-console").onclick = () => setView("console");
$("#view-grid").onclick = () => setView("grid");
$("#view-zones").onclick = () => setView("zones");
$("#view-stack").onclick = () => setView("stack");
$("#view-dash").onclick = () => setView("dash");

let soundOn = store.get("ag-sound", "1") === "1", audio = null;
const soundBtn = $("#btn-sound");
soundBtn.classList.toggle("off", !soundOn);
soundBtn.onclick = () => { soundOn = !soundOn; store.set("ag-sound", soundOn ? "1" : "0"); soundBtn.classList.toggle("off", !soundOn); if (soundOn) chime(); };
document.addEventListener("pointerdown", () => { if (!audio) audio = new (window.AudioContext || window.webkitAudioContext)(); audio.resume(); }, { once: true });
function chime() {
  if (!soundOn || !audio) return;
  const t = audio.currentTime;
  [[880, 0], [660, 0.18], [880, 0.36]].forEach(([f, dt]) => {
    const o = audio.createOscillator(), g = audio.createGain();
    o.type = "sine"; o.frequency.value = f; o.connect(g); g.connect(audio.destination);
    g.gain.setValueAtTime(0.0001, t + dt); g.gain.exponentialRampToValueAtTime(0.25, t + dt + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + dt + 0.16);
    o.start(t + dt); o.stop(t + dt + 0.18);
  });
}

setInterval(tickClock, 1000); tickClock();
setInterval(() => { if (S.cameras.length) renderWall(); }, 500); // lets the in-view hold expire between pushes
function tickClock() {
  const d = new Date();
  $("#clock-time").textContent = d.toLocaleTimeString([], { hour12: false });
  $("#clock-date").textContent = d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }) + " · " + d.toISOString().slice(11, 16) + "Z";
  if (S.alarms.length) renderQueue(); // keep "in zone for" ticking
}

/* ---------- camera wall ---------- */
function makeTile(cam, big = false) {
  const t = $("#tpl-tile").content.firstElementChild.cloneNode(true);
  t.dataset.cam = cam.cam;
  $(".cam-id", t).textContent = cam.cam.replace("cam", "CAM ");
  $(".cam-name", t).textContent = cam.name;
  const mode = $(".mode", t); mode.textContent = cam.mode.toUpperCase(); mode.classList.toggle("ir", cam.mode === "ir");
  const img = $("img", t);
  requestAnimationFrame(() => { if (big || !wallPaused) feed(img, cam.cam, big); });  // once the tile is on the page
  $("img", t).alt = `${cam.name} live`;
  $(".zones", t).innerHTML = zoneMarkup(cam.zones);
  t.dataset.zv = cam.zones_version;
  if (!big) t.onclick = () => openModal({ cam: cam.cam });
  return t;
}

/* Zone overlays, shared by every view. Area = gold dashed polygon, exclusion = grey dotted,
   tripwire = solid line with an arrow pointing to the protected side. Coordinates are normalised. */
const ASPECT = 704 / 480;
function wireArrow([[x1, y1], [x2, y2]], dir) {
  const mx = (x1 + x2) / 2, my = (y1 + y2) / 2, dx = (x2 - x1) * ASPECT, dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1, nx = (dy / len) * dir, ny = (-dx / len) * dir;  // on-screen left of p1->p2
  const L = 0.07, tx = mx + (nx * L) / ASPECT, ty = my + ny * L, hx = (nx * 0.025) / ASPECT, hy = ny * 0.025;
  const px = (-ny * 0.022) / ASPECT, py = nx * 0.022;
  return `M${mx},${my}L${tx},${ty}M${tx - hx + px},${ty - hy + py}L${tx},${ty}L${tx - hx - px},${ty - hy - py}`;
}
function zoneMarkup(zones, opts = {}) {
  return (zones || []).filter((z) => (z.id || z.zone_id) !== "z-all").map((z) => {
    const id = z.id || z.zone_id, pts = z.points || z.polygon, kind = z.kind || "area";
    const cls = `${kind}${opts.sel === id ? " sel" : ""}${z.enabled === false ? " off" : ""}`;
    if (kind === "tripwire" && pts.length === 2) {
      return `<g class="wire ${cls}" data-zone="${id}"><line x1="${pts[0][0]}" y1="${pts[0][1]}" x2="${pts[1][0]}" y2="${pts[1][1]}"/>
        <line class="hit" x1="${pts[0][0]}" y1="${pts[0][1]}" x2="${pts[1][0]}" y2="${pts[1][1]}"/><path class="arrow" d="${wireArrow(pts, z.direction || 1)}"/></g>`;
    }
    return `<polygon class="${cls}" data-zone="${id}" points="${pts.map(([x, y]) => `${x},${y}`).join(" ")}"/>`;
  }).join("");
}

function buildWall() {
  const wall = $("#wall");
  wall.innerHTML = ""; $("#reel").innerHTML = ""; tiles.clear();
  for (const cam of S.cameras) { const t = makeTile(cam); tiles.set(cam.cam, t); wall.appendChild(t); }
  wall.appendChild(h("section", "spot", "")).id = "spot";
  pauseWall(currentView === "dash");
  layoutTiles();
}

/* ---------- console layout: standby (left) / active carousel (middle) ----------
   A camera is active while someone is in a protected zone, held 8 s after they leave so it doesn't bounce
   between panes. Each camera has exactly one tile (one MJPEG stream) that moves between panes. */
const ACTIVE_HOLD_MS = 8000, ROTATE_MS = 8000, STEP_MS = 5000;
const stage = { cam: null, since: 0, pinUntil: 0, lit: new Set(), key: "" };

// Active = someone inside a protected zone (user, 2026-10-23), held 8 s after they leave.
// People merely in view keep the blue highlight but stay on Standby.
const zoneAt = {};
function isActive(c) {
  if (S.occupied[c.cam]) zoneAt[c.cam] = Date.now();
  return Date.now() - (zoneAt[c.cam] || 0) < ACTIVE_HOLD_MS;
}

function layoutTiles() {
  const wall = $("#wall"), reel = $("#reel"), spot = $("#spot");
  if (!spot) return;
  if (currentView === "grid") {
    for (const c of S.cameras) { const t = tiles.get(c.cam); t.classList.remove("front"); wall.insertBefore(t, spot); }
    wall.classList.remove("multi", "no-active");
    wall.dataset.n = S.cameras.length;
    return;
  }
  const active = S.cameras.filter(isActive), idle = S.cameras.filter((c) => !isActive(c));
  for (const c of active) { const t = tiles.get(c.cam); if (t.parentNode !== wall) wall.insertBefore(t, spot); }
  for (const c of idle) { const t = tiles.get(c.cam); if (t.parentNode !== reel) { t.classList.remove("front"); reel.appendChild(t); } }
  $("#strip-sub").textContent = idle.length ? `${idle.length} camera${idle.length > 1 ? "s" : ""} · zones clear` : "all cameras in alarm";
  if (!idle.length && !reel.querySelector(".strip-empty")) reel.appendChild(h("div", "strip-empty", "Every camera has someone in a protected zone."));
  if (idle.length) reel.querySelector(".strip-empty")?.remove();
  runStage(active);
}

function runStage(active) {
  const wall = $("#wall"), now = Date.now();
  const ids = active.map((c) => c.cam), lit = ids.filter((id) => S.occupied[id]);
  for (const id of lit) if (!stage.lit.has(id)) { stage.cam = id; stage.since = now; stage.pinUntil = now + 10000; } // new alarm: front now
  stage.lit = new Set(lit);
  wall.classList.toggle("no-active", !ids.length);  // not "empty": that class is the queue placeholder
  // Two or more cameras in alarm: side by side. An alarm is never rotated off screen.
  const multi = lit.length >= 2;
  wall.classList.toggle("multi", multi);
  wall.style.setProperty("--n", Math.min(lit.length, 2));
  let front;
  if (multi) front = new Set(lit);
  else {
    // an alarmed camera always beats a non-alarmed one, whatever pin or rotation is in force
    if (!ids.includes(stage.cam) || (lit.length && !lit.includes(stage.cam))) { stage.cam = lit[0] || ids[0] || null; stage.since = now; }
    else if (!lit.includes(stage.cam) && now > stage.pinUntil && now - stage.since > ROTATE_MS && ids.length > 1) {
      stage.cam = lit[0] || ids[(ids.indexOf(stage.cam) + 1) % ids.length]; stage.since = now;
    }
    front = new Set(stage.cam ? [stage.cam] : []);
  }
  for (const id of ids) tiles.get(id).classList.toggle("front", front.has(id));
  $("#stage-sub").textContent = !ids.length ? "no one in a protected zone" : multi ? `${lit.length} cameras in alarm` :
    `${ids.length} camera${ids.length > 1 ? "s" : ""}${ids.length > 1 && !lit.length ? " · rotating every 8 s" : ""}`;
  // carousel chips: rebuilt only when the set or the front camera changes, so the progress bar runs smoothly
  const key = ids.join() + "|" + [...front].join() + "|" + lit.join() + "|" + stage.since;
  const bar = $("#stage-bar");
  if (key !== stage.key) {
    stage.key = key;
    const rotating = !multi && ids.length > 1 && !lit.includes(stage.cam);
    const dur = Math.max(ROTATE_MS, stage.pinUntil - now);
    bar.innerHTML = active.map((c) => `<button data-stage="${c.cam}" class="${front.has(c.cam) ? "on" : ""} ${S.occupied[c.cam] ? "lit" : ""}">
      <span class="cam-id">${c.cam.replace("cam", "CAM ")}</span>${esc(c.name)}<span class="n" data-n="${c.cam}"></span>
      ${rotating && front.has(c.cam) ? `<i class="prog" style="animation-duration:${dur}ms"></i>` : ""}</button>`).join("");
  }
  for (const el of bar.querySelectorAll("[data-n]")) {
    const id = el.dataset.n, n = seenAt[id]?.n || 0;
    el.textContent = S.occupied[id] ? "· in zone" : n ? `· ${n}` : "";
  }
}

$("#stage-bar").addEventListener("click", (e) => {
  const b = e.target.closest("[data-stage]"); if (!b) return;
  stage.cam = b.dataset.stage; stage.since = Date.now(); stage.pinUntil = Date.now() + 20000; // operator's pick holds 20 s
  layoutTiles();
});

// Standby column: step one camera every 5 s so different cameras come into view; pause under the mouse.
let reelHover = false;
$("#strip-view").addEventListener("mouseenter", () => { reelHover = true; });
$("#strip-view").addEventListener("mouseleave", () => { reelHover = false; });
setInterval(() => {
  const reel = $("#reel"), view = $("#strip-view"), first = reel.firstElementChild;
  if (currentView !== "console" || reelHover || !first || !first.classList.contains("tile")) return;
  if (reel.scrollHeight <= view.clientHeight + 4) return; // everything already fits
  const step = first.offsetHeight + 10;
  reel.style.transition = "transform .7s ease"; reel.style.transform = `translateY(-${step}px)`;
  setTimeout(() => { reel.style.transition = "none"; reel.style.transform = ""; if (first.parentNode === reel) reel.appendChild(first); }, 720);
}, STEP_MS);

/* ---------- right pane summary ---------- */
let sumHour = null;
async function loadSum() {
  try { const r = await fetch("/api/dash/summary?minutes=60"); if (r.ok) { sumHour = (await r.json()).summary.totals; renderSum(); } } catch {}
}
setInterval(() => { if (currentView === "console") loadSum(); }, 30000);
function renderSum() {
  const live = S.cameras.filter((c) => c.state === "live").length;
  const active = S.cameras.filter(isActive).length;
  const inView = S.cameras.reduce((n, c) => n + (c.state === "live" ? c.tracks || 0 : 0), 0);
  const open = S.alarms.filter((a) => a.state !== "CLEARED").length;
  const fmtS = (v) => v == null ? "—" : `${v.toFixed(v < 10 ? 1 : 0)} s`;
  const t = sumHour || {};
  $("#sum").innerHTML = `<div class="sum-live">
      <div class="blue"><b>${inView}</b><span>people in view</span></div>
      <div><b>${active}<small style="font-size:13px;color:var(--on-ground-2)">/${live}</small></b><span>cameras active</span></div>
      <div class="${open ? "crit" : ""}"><b>${open}</b><span>open alarms</span></div></div>
    <div class="sum-hour"><h4>Last hour <a id="sum-dash">Dashboard ›</a></h4>
      <div><span>Zone entries</span><b>${t.zone_entries ?? "—"}</b></div><div><span>Alarms</span><b>${t.alarms ?? "—"}</b></div>
      <div><span>Alarm latency</span><b>${fmtS(t.median_latency_s)}</b></div><div><span>Time to ack</span><b>${fmtS(t.median_time_to_ack_s)}</b></div></div>`;
}
document.addEventListener("click", (e) => { if (e.target.closest("#sum-dash")) setView("dash"); });

function tileState(t, cam) {
  const open = S.alarms.find((a) => a.cam_id === cam.cam && a.state === "NEW");
  const lit = !!S.occupied[cam.cam];
  t.classList.toggle("lit", lit);
  t.classList.toggle("pending", !!open);
  t.classList.toggle("stale", cam.state !== "live");
  if (t.dataset.zv !== String(cam.zones_version)) { $(".zones", t).innerHTML = zoneMarkup(cam.zones); t.dataset.zv = cam.zones_version; }
  // hold the highlight briefly: one missed detection frame shouldn't make the tile flicker
  const n = cam.state === "live" ? cam.tracks || 0 : 0, hold = (seenAt[cam.cam] ||= { at: 0, n: 0 });
  if (n > 0) { hold.at = Date.now(); hold.n = n; }
  const seen = Date.now() - hold.at < 1500;
  t.classList.toggle("seen", seen);
  if (seen) $(".people span", t).textContent = `${hold.n} ${hold.n === 1 ? "person" : "people"} in view`;
  const a = S.alarms.find((x) => x.alarm_id === S.occupied[cam.cam]);
  $(".banner-text", t).textContent = a ? `Person in zone · ${a.zones.join(", ")}${a.inside > 1 ? ` · ${a.inside}` : ""}` : "Person in zone";
  $(".fps", t).textContent = cam.state === "live" ? `${cam.fps.toFixed(0)} fps` : cam.state;
}

function renderWall() {
  for (const cam of S.cameras) { const t = tiles.get(cam.cam); if (t) tileState(t, cam); }
  if (currentView !== "dash") layoutTiles();
  if (currentView === "console") renderSum();
  const live = S.cameras.filter((c) => c.state === "live").length;
  setChip("#chip-cams", live === S.cameras.length && live > 0, `${live}/${S.cameras.length || 5}`);
  const dets = S.cameras.filter((c) => c.detector && c.state === "live").map((c) => c.det_ms);
  setChip("#chip-det", dets.length > 0, dets.length ? `${Math.round(dets.reduce((a, b) => a + b, 0) / dets.length)} ms` : "off");
  setChip("#chip-bus", S.system.bus);
  renderSpot();
  if (window.dashLive) window.dashLive();
  if (window.stackLive) window.stackLive();
  // posture
  const p = $("#posture"), occ = Object.keys(S.occupied).length, nnew = S.alarms.filter((a) => a.state === "NEW").length;
  p.className = "posture" + (occ ? " alarm" : nnew ? " pending" : "");
  $(".posture-text", p).textContent = occ ? `Intrusion · ${occ} camera${occ > 1 ? "s" : ""}` : nnew ? `${nnew} alarm${nnew > 1 ? "s" : ""} to review` : "Perimeter secure";
}

function setChip(sel, ok, val) {
  const c = $(sel); c.classList.toggle("ok", !!ok); c.classList.toggle("bad", !ok);
  if (val != null) $("b", c).textContent = val;
}

function renderSpot() {
  const spot = $("#spot"); if (!spot) return;
  const a = S.alarms.find((x) => x.occupied && x.state !== "CLEARED") || S.alarms.find((x) => x.state === "NEW");
  const key = a ? `${a.alarm_id}:${a.score}:${a.inside}:${a.state}:${(a.trail || []).length}` : `calm:${S.alarms.length}`;
  if (spot.dataset.key === key && !a) return;
  spot.dataset.key = key;
  if (!a) {
    const today = S.alarms.length, lat = S.alarms.map((x) => x.latency_s).filter((x) => x >= 0);
    const med = lat.length ? lat.sort((x, y) => x - y)[Math.floor(lat.length / 2)] : null;
    spot.innerHTML = `<h3>Site status</h3>
      <div class="calm"><div>
        <svg viewBox="0 0 80 80"><circle class="ring" cx="40" cy="40" r="30"/><circle class="ring b" cx="40" cy="40" r="30"/><circle class="core" cx="40" cy="40" r="7"/></svg>
        <div class="big">All clear</div><div class="muted">No one in a protected zone</div></div></div>
      <div class="stats">
        <div class="stat"><b>${S.cameras.filter((c) => c.state === "live").length}</b><span>cameras live</span></div>
        <div class="stat"><b>${today}</b><span>alarms this session</span></div>
        <div class="stat"><b>${med == null ? "—" : med.toFixed(2) + " s"}</b><span>median alarm latency</span></div>
      </div>`;
    return;
  }
  spot.innerHTML = `<h3>${a.occupied ? "Live intrusion" : "Awaiting acknowledgment"}</h3>
    <div class="spot-alarm">
      <img src="/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}" alt="person crop">
      <div class="facts">
        <div class="t">Person detected</div>
        <div><b>${esc(a.cam_name)}</b></div>
        <div class="muted">${esc(a.zones.join(", "))}</div>
        <div class="muted">${fmtTime(a.raised_at)} · ${a.people} ${a.people > 1 ? "people" : "person"}</div>
        <div class="muted">${a.mode === "ir" ? "Thermal: colour unavailable" : "Description pending"}</div>
        ${trailLine(a)}
        <div style="margin-top:auto;display:flex;gap:8px">
          ${a.state === "NEW" ? `<button class="btn primary" data-act="ack" data-id="${a.alarm_id}">Acknowledge</button>` : ""}
          <button class="btn" data-open="${a.alarm_id}">View</button>
        </div>
      </div>
    </div>`;
}

/* ---------- following across cameras ---------- */
// A handoff is a *possible* match from appearance plus camera layout and walking time, never an identity.
function stepText(st) {
  const other = esc(st.dir === "next" ? st.to_cam_name : st.from_cam_name);
  if (st.walk_s < 0) return `Also in view on ${other}`;
  const s = Math.round(st.walk_s);
  return st.dir === "next" ? `Possibly seen next on ${other}, ${s} s later` : `Possibly arrived from ${other}, ${s} s walk`;
}
function trailLine(a) {  // the card shows the latest two steps; the detail view shows them all
  const t = a.trail || [], last = t.slice(-2);
  return (t.length > 2 ? `<div class="meta trail">+ ${t.length - 2} earlier camera link${t.length > 3 ? "s" : ""}</div>` : "") +
    last.map((st) => `<div class="meta trail">${st.dir === "next" ? "→" : "←"} ${stepText(st)}</div>`).join("");
}
function trailFull(a) {
  if (!(a.trail || []).length) return "";
  const linked = S.alarms.filter((x) => x.incident_id === a.incident_id && x.alarm_id !== a.alarm_id);
  return `<div class="trail-box"><div class="k">Followed across cameras${linked.length ? ` · incident ${esc(a.incident_id)}` : ""}</div>
    ${a.trail.map((st) => `<div class="step">
      <img src="/api/alarms/${a.alarm_id}/trail/${st.handoff_id}.jpg" alt="the other camera's view" onerror="this.style.visibility='hidden'">
      <div><div>${stepText(st)}</div>
        <div class="muted">${fmtTime(st.dir === "next" ? st.arrived_at : st.left_at)} · appearance match ${st.similarity.toFixed(2)}</div>
        ${st.alarm_id && st.alarm_id !== a.alarm_id ? `<button class="btn ghost" data-open="${st.alarm_id}">Open that alarm</button>` : ""}</div>
    </div>`).join("")}
    <p class="hedge">A possible match from clothing and build, camera layout and walking time. Confirm on the video.</p></div>`;
}

/* ---------- alarm queue ---------- */
function card(a) {
  const c = h("div", `card ${a.state}`);
  c.dataset.id = a.alarm_id;
  c.innerHTML = `<div class="thumb" style="background-image:url('/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}')"></div>
    <div>
      <div class="t">Person detected <span class="tag ${a.state}">${a.state === "ACKNOWLEDGED" ? "ack" : a.state.toLowerCase()}</span>
        ${a.occupied ? `<span class="tag in">in zone</span>` : ""}</div>
      <div class="meta">${esc(a.cam_id.replace("cam", "Cam "))} · ${esc(a.cam_name)}</div>
      <div class="meta">${esc(a.zones.join(", "))} · ${a.people} ${a.people > 1 ? "people" : "person"}</div>
      <div class="mono">${fmtTime(a.raised_at)} · ${a.occupied ? "in zone " + since(a.raised_at) : "latency " + a.latency_s.toFixed(2) + " s"}</div>
      ${trailLine(a)}
      <div class="acts">
        ${a.state === "NEW" ? `<button class="btn primary" data-act="ack" data-id="${a.alarm_id}">Acknowledge</button>` : ""}
        ${a.state !== "CLEARED" ? `<button class="btn" data-act="clear" data-id="${a.alarm_id}">Clear</button>` : ""}
      </div>
    </div>`;
  c._src = c.innerHTML;
  return c;
}

function syncList(el, items, emptyText) {
  const want = new Map(items.map((a) => [a.alarm_id, a]));
  for (const node of [...el.children]) if (!want.has(node.dataset.id)) node.remove();
  let prev = null;
  for (const a of items) {
    let node = el.querySelector(`[data-id="${a.alarm_id}"]`);
    const fresh = card(a);
    if (node) {  // update in place, and only when it changed, so a click mid-render isn't lost
      if (node.className !== fresh.className) node.className = fresh.className;
      if (node._src !== fresh._src) { node.innerHTML = fresh.innerHTML; node._src = fresh._src; }
    } else node = fresh;
    if (prev ? prev.nextSibling !== node : el.firstChild !== node) el.insertBefore(node, prev ? prev.nextSibling : el.firstChild);
    prev = node;
  }
  const empty = el.querySelector(".empty");
  if (!items.length && !empty && emptyText) el.appendChild(h("div", "empty", emptyText));
  if (items.length && empty) empty.remove();
}

function renderQueue() {
  const open = S.alarms.filter((a) => a.state !== "CLEARED")
    .sort((x, y) => (x.state === "NEW") - (y.state === "NEW") || x.occupied - y.occupied || new Date(x.raised_at) - new Date(y.raised_at)).reverse();
  const done = S.alarms.filter((a) => a.state === "CLEARED");
  syncList($("#queue"), open, "No open alarms.<br>Zones are armed on all cameras.");
  syncList($("#history"), done);
  const n = open.filter((a) => a.state === "NEW").length;
  $("#count-new").textContent = n; $("#count-new").classList.toggle("hot", n > 0);
  $("#count-ack").textContent = open.length - n;
  $("#count-clear").textContent = done.length;
}

/* ---------- popup ---------- */
function toast(a) {
  const t = h("div", "toast");
  const ms = 10000;
  t.innerHTML = `<img src="/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}" alt="">
    <div>
      <div class="k"><span class="pulse"></span>Alarm · ${esc(a.cam_id.replace("cam", "Cam "))}${a.mode === "ir" ? " · thermal" : ""}</div>
      <div class="h">Person detected</div>
      <div class="d">${esc(a.cam_name)} — ${esc(a.zones.join(", "))}</div>
      <div class="m">${fmtTime(a.raised_at)} · confidence ${a.score.toFixed(2)} · alarm in ${a.latency_s.toFixed(2)} s</div>
      <div class="acts">
        <button class="btn" data-act="ack" data-id="${a.alarm_id}">Acknowledge</button>
        <button class="btn ghost" data-open="${a.alarm_id}">View camera</button>
      </div>
    </div>
    <div class="timer" style="animation-duration:${ms}ms"></div>`;
  $("#toasts").prepend(t);
  while ($("#toasts").children.length > 3) $("#toasts").lastChild.remove();
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 350); }, ms);
  chime();
}

/* ---------- modal ---------- */
function openModal({ cam, alarm }) {
  modalAlarm = alarm || null;
  modalCam = cam || S.alarms.find((a) => a.alarm_id === alarm)?.cam_id;
  const c = S.cameras.find((x) => x.cam === modalCam); if (!c) return;
  const body = $("#modal-body");
  body.innerHTML = "";
  const t = makeTile(c, true); t.id = "modal-tile"; body.appendChild(t);
  body.appendChild(h("div", "side")).id = "modal-side";
  $("#modal").hidden = false;
  renderModal();
}
function closeModal() { $("#modal").hidden = true; $("#modal-body").innerHTML = ""; modalAlarm = modalCam = null; }
$("#modal-close").onclick = closeModal;
$("#modal").onclick = (e) => { if (e.target.id === "modal") closeModal(); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

function renderModal() {
  if ($("#modal").hidden) return;
  const c = S.cameras.find((x) => x.cam === modalCam); const t = $("#modal-tile");
  if (c && t) tileState(t, c);
  const a = S.alarms.find((x) => x.alarm_id === modalAlarm) || S.alarms.find((x) => x.cam_id === modalCam && x.state !== "CLEARED");
  const side = $("#modal-side");
  const rows = (pairs) => pairs.map(([k, v]) => `<div class="row"><span>${k}</span><span>${v}</span></div>`).join("");
  if (!a) {
    side.innerHTML = `<h3>${esc(c.name)}</h3>${rows([["Camera", c.cam], ["Mode", c.mode === "ir" ? "Thermal (IR)" : "Day (EO)"],
      ["Frame rate", `${c.fps} fps`], ["Detector", `${c.det_ms} ms`], ["People tracked", c.tracks],
      ["Zones", (c.zones || []).map((z) => esc(z.name)).join(", ")]])}<p class="hedge">No open alarm on this camera.</p>`;
    return;
  }
  side.innerHTML = `<h3>Person detected</h3>
    ${rows([["Alarm", a.alarm_id], ["State", a.state], ["Camera", `${a.cam_id} · ${esc(a.cam_name)}`], ["Zone", esc(a.zones.join(", "))],
      ["Raised", fmtTime(a.raised_at)], ["Alarm latency", `${a.latency_s.toFixed(2)} s`], ["People", a.people],
      ["In zone now", a.inside], ["Confidence", a.score.toFixed(2)], ["Height in frame", `${a.box_h_px} px`]])}
    <img class="crop" src="/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}" alt="best view of the person">
    ${trailFull(a)}
    <p class="hedge">${a.mode === "ir" ? "Thermal camera: clothing colour is not observable and is reported as unknown." : "Appearance description is added by the description step (not yet enabled)."} The system describes; it never identifies.</p>
    <div class="audit">${a.audit.map((x) => `<div><span class="at">${fmtTime(x.at)}</span><span>${esc(x.action)} · ${esc(x.by)}${x.note ? " — " + esc(x.note) : ""}</span></div>`).join("")}</div>
    <div class="acts">
      ${a.state === "NEW" ? `<button class="btn primary" data-act="ack" data-id="${a.alarm_id}">Acknowledge</button>` : ""}
      ${a.state !== "CLEARED" ? `<button class="btn warn" data-act="clear" data-id="${a.alarm_id}">Clear</button>` : ""}
    </div>`;
}

/* ---------- actions ---------- */
document.addEventListener("click", async (e) => {
  const tst = e.target.closest(".toast");
  if (tst && e.target.closest("button")) { tst.classList.add("out"); setTimeout(() => tst.remove(), 350); }
  const b = e.target.closest("[data-act]");
  if (b) {
    e.stopPropagation();
    b.disabled = true;
    await fetch(`/api/alarms/${b.dataset.id}/${b.dataset.act}`, { method: "POST" }).catch(() => {});
    return;
  }
  const o = e.target.closest("[data-open]");
  if (o) { e.stopPropagation(); openModal({ alarm: o.dataset.open }); return; }
  const cardEl = e.target.closest(".card");
  if (cardEl) openModal({ alarm: cardEl.dataset.id });
}, true);

/* ---------- state ---------- */
function apply(next) {
  const hadCams = S.cameras.length;
  S = next;
  if (S.cameras.length && (!hadCams || S.cameras.length !== tiles.size)) buildWall();
  for (const a of S.alarms) {
    if (!known.has(a.alarm_id)) { known.add(a.alarm_id); if (!firstState && a.state === "NEW") toast(a); }
  }
  firstState = false;
  renderWall(); renderQueue(); renderModal();
}

async function start() {
  try { VISION = (await (await fetch("/api/config")).json()).vision_url.replace(/\/$/, ""); } catch {}
  setView(store.get("ag-view", "console"));
  try { apply(await (await fetch("/api/state")).json()); } catch {}
  const es = new EventSource("/api/stream");
  es.onmessage = (m) => apply(JSON.parse(m.data));
  es.onerror = () => setChip("#chip-bus", false);
}
start();
