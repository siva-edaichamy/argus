// Argus console. No framework, no network beyond ag-console and ag-vision.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const h = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (iso) => new Date(iso).toLocaleTimeString([], { hour12: false });
const since = (iso) => {
  const s = Math.max(0, (Date.now() - new Date(iso)) / 1000);
  return s < 60 ? `${s.toFixed(0)} s` : s < 3600 ? `${Math.floor(s / 60)} m ${Math.floor(s % 60)} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} m`;
};
const store = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };

let VISION = "/api";  // camera frames come through the console (see /api/config)
let TRIAGE_ON = false;  // from /api/config: pop-ups wait for triage only when it runs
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
let gridOn = store.get("ag-grid", "0") === "1";  // Live view: every camera at once instead of the patrol
function setView(v) {
  if (v === "grid" || v === "split") gridOn = true;  // Grid was its own tab before 2026-10-24
  v = { wall: "console", grid: "console", split: "console" }[v] || v;
  currentView = v;
  const dashOn = v === "dash", zedOn = v === "zones", stackOn = v === "stack";
  $(".layout").hidden = dashOn || zedOn || stackOn;
  $("#dash").hidden = !dashOn;
  $("#zed").hidden = !zedOn;
  $("#stack").hidden = !stackOn;
  setGrid(gridOn);
  for (const k of ["console", "dash", "zones", "stack"]) $(`#view-${k}`).classList.toggle("on", v === k);
  pauseWall(dashOn || zedOn || stackOn);
  if (zedOn && window.zedShow) window.zedShow();
  if (stackOn && window.stackShow) window.stackShow();
  if (dashOn && window.dashShow) window.dashShow();
  store.set("ag-view", v);
  document.body.dataset.view = v;  // the open-alarm pill hides on Live, where the Alarms pane shows the same
}
function setGrid(on) {
  gridOn = on;
  $(".layout").classList.toggle("grid", on);
  $("#btn-grid").classList.toggle("on", on);
  $("#btn-grid span").textContent = on ? "Patrol" : "All cameras";
  $("#btn-grid").title = on ? "Back to one large camera, with the others up next" : "Show every camera at once";
  store.set("ag-grid", on ? "1" : "0");
  if (S.cameras.length) layoutTiles();
}
$("#btn-grid").onclick = () => setGrid(!gridOn);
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
    if (!img.offsetParent) { setTimeout(next, 1000); return; }  // hidden (the folded strip on a phone): no frames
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
  const mode = $(".mode", t); mode.textContent = cam.mode === "ir" ? "Thermal" : ""; mode.hidden = cam.mode !== "ir"; mode.classList.add("ir");
  const img = $("img", t);
  requestAnimationFrame(() => { if (big || !wallPaused) feed(img, cam.cam, big); });  // once the tile is on the page
  $("img", t).alt = `${cam.name} live`;
  t.style.setProperty("--ar", camAspect(cam));
  $(".zones", t).innerHTML = zoneMarkup(cam.zones, { ar: camAspect(cam) });
  t.dataset.zv = `${cam.zones_version}:${camAspect(cam)}`;
  if (!big) t.onclick = () => openModal({ cam: cam.cam });
  return t;
}

/* Zone overlays, shared by every view. Area = gold dashed polygon, exclusion = grey dotted,
   tripwire = solid line with an arrow pointing to the protected side. Coordinates are normalised, so the
   arrow needs the shape of the picture it is drawn on to come out square to the line. */
const SD_ASPECT = 704 / 480;
const camAspect = (cam) => (cam?.size?.[0] && cam.size[1] ? cam.size[0] / cam.size[1] : SD_ASPECT);
function wireArrow([[x1, y1], [x2, y2]], dir, ar = SD_ASPECT) {
  const mx = (x1 + x2) / 2, my = (y1 + y2) / 2, dx = (x2 - x1) * ar, dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1, nx = (dy / len) * dir, ny = (-dx / len) * dir;  // on-screen left of p1->p2
  const L = 0.07, tx = mx + (nx * L) / ar, ty = my + ny * L, hx = (nx * 0.025) / ar, hy = ny * 0.025;
  const px = (-ny * 0.022) / ar, py = nx * 0.022;
  return `M${mx},${my}L${tx},${ty}M${tx - hx + px},${ty - hy + py}L${tx},${ty}L${tx - hx - px},${ty - hy - py}`;
}
function zoneMarkup(zones, opts = {}) {
  return (zones || []).filter((z) => (z.id || z.zone_id) !== "z-all").map((z) => {
    const id = z.id || z.zone_id, pts = z.points || z.polygon, kind = z.kind || "area";
    const cls = `${kind}${opts.sel === id ? " sel" : ""}${z.enabled === false ? " off" : ""}`;
    if (kind === "tripwire" && pts.length === 2) {
      return `<g class="wire ${cls}" data-zone="${id}"><line x1="${pts[0][0]}" y1="${pts[0][1]}" x2="${pts[1][0]}" y2="${pts[1][1]}"/>
        <line class="hit" x1="${pts[0][0]}" y1="${pts[0][1]}" x2="${pts[1][0]}" y2="${pts[1][1]}"/><path class="arrow" d="${wireArrow(pts, z.direction || 1, opts.ar)}"/></g>`;
    }
    return `<polygon class="${cls}" data-zone="${id}" points="${pts.map(([x, y]) => `${x},${y}`).join(" ")}"/>`;
  }).join("");
}

function buildWall() {
  const wall = $("#wall");
  finishStep(); wall.innerHTML = ""; $("#reel").innerHTML = ""; tiles.clear();
  for (const cam of S.cameras) { const t = makeTile(cam); tiles.set(cam.cam, t); $("#reel").appendChild(t); }
  pauseWall(currentView !== "console");
  layoutTiles();
}

/* ---------- Live view: patrol (one large camera, the rest up next) ----------
   Quiet: the centre shows one camera; every PATROL_MS the column on the left slides up one place and its
   top camera takes the centre, so every view gets a turn in case detection misses something (user,
   2026-10-24). The mouse over either pane pauses it. Each camera has exactly one tile (one feed) that
   moves between the panes.

   Someone in a protected zone: the centre splits into a lane on top and one large camera below, and the
   sizes never change with how many cameras are busy (user, 2026-10-26). The lane holds the other
   cameras with someone in a zone and drifts slowly left to right; the camera that reaches the right edge
   drops into the large view for WATCH_MS, then rejoins the lane on the left. A camera stays in the
   rotation until HOLD_MS after its zone clears. An alarm never waits: the first busy camera goes straight
   to the large view. */
const HOLD_MS = 8000, PATROL_MS = 12000, SLIDE_MS = 1200, FADE_MS = 650, WATCH_MS = 30000;
const patrol = { cam: null, next: Date.now() + PATROL_MS, busy: false, swap: false, timers: [] };
const watch = { focus: null, lane: [], t: 0 };  // lane: cam ids left to right; t: ms of the focus camera's turn

const zoneAt = {};
function isActive(c) {
  if (S.occupied[c.cam]) zoneAt[c.cam] = Date.now();
  return Date.now() - (zoneAt[c.cam] || 0) < HOLD_MS;
}
// Bring the rotation up to date: quiet cameras leave, newly busy ones join the lane on the left.
function syncWatch() {
  const active = new Set(S.cameras.filter(isActive).map((c) => c.cam));
  watch.lane = watch.lane.filter((id) => active.has(id));
  if (watch.focus && !active.has(watch.focus)) watch.focus = null;
  for (const c of S.cameras) if (active.has(c.cam) && c.cam !== watch.focus && !watch.lane.includes(c.cam)) watch.lane.unshift(c.cam);
  if (!watch.focus && watch.lane.length) { watch.focus = watch.lane.pop(); watch.t = 0; }
}
// The camera in the large view while someone is in a zone (empty when quiet: the patrol has the centre).
function focusCams() { syncWatch(); return watch.focus ? [watch.focus] : []; }
function rotateWatch() {
  if (!watch.focus || !watch.lane.length) return;
  watch.lane.unshift(watch.focus);
  watch.focus = watch.lane.pop();
  watch.t = 0;
  layoutTiles();
}
// The lane drifts one tile to the right over each turn, so the next camera reaches the edge as its turn starts.
// Timed by the clock, not by frames: a background window gets few animation frames, but turns still run.
let tickAt = 0;
function watchTick() {
  const now = performance.now(), dt = tickAt ? Math.min(now - tickAt, 1500) : 0; tickAt = now;
  const row = $("#lane-row");
  if (!watch.focus || currentView !== "console" || gridOn) { row.style.transform = ""; return; }
  if (!hoverPause) watch.t += dt;
  // One empty slot is kept at the right end: the rightmost camera drifts across it and its right edge meets
  // the lane's edge exactly as its turn starts, so it is in sight the whole way (user, 2026-10-26).
  const first = row.querySelector(".tile"), step = first ? first.offsetWidth + 10 : 0;
  row.style.paddingRight = `${step + 8}px`;
  row.style.transform = watch.lane.length ? `translateX(${(Math.min(watch.t, WATCH_MS) / WATCH_MS) * step}px)` : "";
  if (watch.t >= WATCH_MS) { if (watch.lane.length) rotateWatch(); else watch.t = 0; }
  const sub = !S.occupied[watch.focus] ? "just left the zone"
    : watch.lane.length ? `${watch.lane.length + 1} cameras · next in ${Math.max(1, Math.ceil((WATCH_MS - watch.t) / 1000))} s` : "";
  if ($("#stage-sub").textContent !== sub) $("#stage-sub").textContent = sub;
}
const watchFrame = () => { watchTick(); requestAnimationFrame(watchFrame); };  // smooth drift while visible
requestAnimationFrame(watchFrame);
setInterval(watchTick, 500);  // and the turns keep time when frames are throttled

function layoutTiles() {
  const wall = $("#wall"), reel = $("#reel"), lane = $("#lane-row");
  if (!tiles.size) return;
  if (gridOn) {
    finishStep();
    $(".center").classList.remove("watching");
    for (const c of S.cameras) { const t = tiles.get(c.cam); t.classList.remove("front"); wall.appendChild(t); }
    wall.classList.remove("multi"); wall.dataset.n = S.cameras.length;
    $("#stage-title").textContent = "All cameras";
    $("#stage-sub").textContent = Object.keys(S.occupied).length ? "" : "zones clear";
    return;
  }
  const focus = focusCams();
  if (patrol.busy && patrol.swap) {     // mid-swap of the centre camera
    if (!focus.length) return;          // finishStep() places the tiles
    finishStep();                       // an alarm never waits on the patrol's animation
  }
  if (!tiles.has(patrol.cam)) patrol.cam = reel.querySelector(".tile")?.dataset.cam || S.cameras[0].cam;
  const centre = focus.length ? focus[0] : patrol.cam, queued = new Set(focus.length ? watch.lane : []);
  for (const c of S.cameras) {
    const t = tiles.get(c.cam);
    if (c.cam === centre) {
      if (t.parentNode !== wall) { t.classList.remove("front"); wall.appendChild(t); requestAnimationFrame(() => t.classList.add("front")); }  // fades in
      else t.classList.add("front");
    } else if (!queued.has(c.cam) && t.parentNode !== reel) { t.classList.remove("front"); reel.appendChild(t); }
  }
  // the lane, left to right; only move a tile when its place is wrong, so the feeds don't restart
  for (const [i, id] of (focus.length ? watch.lane : []).entries()) {
    const t = tiles.get(id);
    t.classList.remove("front");
    if (lane.children[i] !== t) lane.insertBefore(t, lane.children[i] || null);
  }
  wall.classList.remove("multi");
  $(".center").classList.toggle("watching", focus.length > 0);
  $("#stage-title").textContent = focus.length ? "Watching" : "Patrol";  // the header pill already says "Zone occupied"
  $("#stage-title").classList.toggle("crit", focus.length > 0);
  if (!focus.length) $("#stage-sub").textContent = "zones clear";  // while watching, watchTick keeps it current
  $("#strip-title").textContent = `${focus.length ? "Other cameras" : "Up next"} · ${reel.querySelectorAll(".tile").length}`;
  const empty = reel.querySelector(".strip-empty");
  if (!reel.querySelector(".tile") && !empty) reel.appendChild(h("div", "strip-empty", "Every camera has someone in a protected zone."));
  if (reel.querySelector(".tile") && empty) empty.remove();
}

// Narrow screens: the other cameras fold away below the alarms and the selected feed (CSS shows the toggle).
const stripEl = $(".strip");
function setStrip(open) {
  stripEl.classList.toggle("open", open); store.set("ag-strip", open ? "1" : "0");
  $("#strip-toggle").textContent = open ? "Hide" : "Show"; $("#strip-toggle").setAttribute("aria-expanded", String(open));
}
setStrip(store.get("ag-strip", "0") === "1");
$("#strip-toggle").onclick = () => setStrip(!stripEl.classList.contains("open"));

// One patrol step: the column slides up one tile; when quiet, its top camera fades into the centre and the
// centre camera goes to the bottom of the column.
let hoverPause = false;
for (const sel of ["#strip-view", "#wall", "#lane"]) {
  $(sel).addEventListener("mouseenter", () => { hoverPause = true; });
  $(sel).addEventListener("mouseleave", () => { hoverPause = false; patrol.next = Math.max(patrol.next, Date.now() + 3000); });
}
setInterval(() => {
  if (currentView !== "console" || gridOn || hoverPause || patrol.busy || Date.now() < patrol.next) return;
  patrol.next = Date.now() + PATROL_MS;
  const reel = $("#reel"), view = $("#strip-view"), first = reel.querySelector(".tile");
  if (!first) return;
  const quiet = !focusCams().length, slides = reel.scrollHeight > view.clientHeight + 4;
  patrol.busy = true; patrol.swap = quiet;
  if (slides) { reel.style.transition = `transform ${SLIDE_MS}ms ease-in-out`; reel.style.transform = `translateY(-${first.offsetHeight + 10}px)`; }
  patrol.timers.push(setTimeout(() => {
    reel.style.transition = "none"; reel.style.transform = "";
    if (!quiet) { if (first.parentNode === reel) reel.appendChild(first); finishStep(); return; }
    const out = tiles.get(patrol.cam);
    patrol.cam = first.dataset.cam;
    $("#wall").appendChild(first);
    requestAnimationFrame(() => { first.classList.add("front"); out?.classList.remove("front"); });  // cross-fade
    patrol.timers.push(setTimeout(finishStep, FADE_MS));
  }, slides ? SLIDE_MS : 0));
}, 500);
function finishStep() {
  if (!patrol.busy) return;
  patrol.timers.forEach(clearTimeout); patrol.timers = [];
  const reel = $("#reel"); reel.style.transition = "none"; reel.style.transform = "";
  patrol.busy = patrol.swap = false;
  layoutTiles();
}

/* ---------- system status: one chip; the details are in its tooltip ---------- */
function renderSystem() {
  const n = S.cameras.length, live = S.cameras.filter((c) => c.state === "live").length;
  const dets = S.cameras.filter((c) => c.detector && c.state === "live").map((c) => c.det_ms);
  const det = dets.length ? `${Math.round(dets.reduce((a, b) => a + b, 0) / dets.length)} ms` : "off";
  const problems = [
    !n ? "No cameras" : live < n ? `${n - live} camera${n - live > 1 ? "s" : ""} offline` : "",
    n && live && !dets.length ? "Detector offline" : "",
    !S.system.bus ? "Event bus offline" : "",
  ].filter(Boolean);
  const chip = $("#chip-sys");
  // shown only when something is wrong: "System OK" next to the Live tab said the same thing twice (user, 2026-10-26)
  chip.hidden = !problems.length;
  chip.classList.toggle("bad", problems.length > 0);
  $("span", chip).textContent = problems[0] || "";
  chip.title = `${live}/${n} cameras live · person detector ${det} per frame · event bus ${S.system.bus ? "connected" : "offline"}\nClick for how it works`;
  renderHub();
}
$("#chip-sys").onclick = () => setView("stack");

/* ---------- a site of a fleet: its link to the operations centre ---------- */
let SITE = null;  // from /api/config; null in a single deployment
function renderHub() {
  const el = $("#hublink"), h = S.hub;
  el.hidden = !h;
  if (!h) return;
  const up = h.link === "up", wait = h.backlog ? ` · ${h.backlog} waiting to send` : "";
  const mins = h.down_for_s >= 60 ? ` ${Math.round(h.down_for_s / 60)} min` : h.down_for_s ? ` ${h.down_for_s} s` : "";
  el.classList.toggle("down", !up);
  $(".hl-text", el).textContent = up ? "Operations centre linked" + wait
    : (h.link === "down" ? "Link to operations centre down" : "Operations centre unreachable") + mins + wait;
  el.title = up ? "Events reach the operations centre as they happen. Alarms here never wait for it."
    : "Alarms, triage and following carry on here. Events wait at this site and are sent, alarms first, when the link returns.";
  const btn = $("#hublink-btn");
  btn.textContent = h.simulated_outage ? "Restore link" : "Cut link (demo)";
  btn.title = h.simulated_outage ? "Restore the site's WAN link" : "Simulate losing the site's WAN link";
}
$("#hublink-btn").onclick = async () => {
  const b = $("#hublink-btn");
  b.disabled = true;
  try {
    const r = await fetch("/api/hublink", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ up: !!S.hub?.simulated_outage }) });
    if (r.ok) { const st = await r.json(); S.hub = { ...S.hub, ...st }; renderHub(); }
  } finally { b.disabled = false; }
};
$("#openpill").onclick = () => setView("console");

function tileState(t, cam) {
  const open = S.alarms.find((a) => a.cam_id === cam.cam && a.state === "NEW");
  const lit = !!S.occupied[cam.cam];
  t.classList.toggle("lit", lit);
  t.classList.toggle("pending", !!open);
  t.classList.toggle("stale", cam.state !== "live");
  const ar = camAspect(cam), zv = `${cam.zones_version}:${ar}`;  // the picture's shape arrives with its first frame
  if (t.dataset.zv !== zv) { t.style.setProperty("--ar", ar); $(".zones", t).innerHTML = zoneMarkup(cam.zones, { ar }); t.dataset.zv = zv; }
  // Only people inside a zone are counted (user, 2026-10-29): everyone else in the picture is not the officer's
  // concern. Held briefly so one missed detection frame doesn't make the count flicker.
  const a = S.alarms.find((x) => x.alarm_id === S.occupied[cam.cam]);
  const n = lit && a ? a.inside : 0, hold = (seenAt[cam.cam] ||= { at: 0, n: 0 });
  if (n > 0) { hold.at = Date.now(); hold.n = n; }
  const seen = Date.now() - hold.at < 1500;
  t.classList.toggle("seen", seen);
  if (seen) $(".people span", t).textContent = `${hold.n} ${hold.n === 1 ? "person" : "people"} in the zone`;
  // Each badge says one thing: red banner = someone inside a zone now; amber = an alarm still to act on.
  // Hidden ones carry no text and are aria-hidden, so nothing reads a stale "occupied" off an idle tile.
  $(".banner", t).setAttribute("aria-hidden", String(!lit));
  // the red tile already says "occupied", and the count says how many: the banner adds only where
  const where = a ? a.zones.join(", ") : "";
  $(".banner-text", t).textContent = lit ? where || "Zone occupied" : "";
  $(".banner", t).setAttribute("aria-label", lit ? `Zone occupied${where ? ": " + where : ""}` : "");
  const unclosed = S.alarms.some((x) => x.cam_id === cam.cam && x.state !== "CLEARED");
  t.classList.toggle("has-open", unclosed);
  $(".badge-open", t).setAttribute("aria-hidden", String(!unclosed || lit));
}

function renderWall() {
  for (const cam of S.cameras) { const t = tiles.get(cam.cam); if (t) tileState(t, cam); }
  if (currentView === "console") layoutTiles();
  renderSystem();
  if (window.dashLive) window.dashLive();
  if (window.stackLive) window.stackLive();
  // header: two separate facts. Occupied = someone inside a zone now; open alarms = work not yet cleared.
  const p = $("#posture"), occ = Object.keys(S.occupied).length;
  const open = S.alarms.filter((a) => a.state !== "CLEARED"), nnew = open.filter((a) => a.state === "NEW").length;
  p.className = "posture" + (occ ? " alarm" : "");
  $(".posture-text", p).textContent = occ ? `Zone occupied · ${occ} camera${occ > 1 ? "s" : ""}` : "Zones clear";
  const op = $("#openpill");  // only seen off Live (CSS): there it is the one sign that alarms are waiting
  // Routine alarms are counted apart, as in the Alarms pane, so the pill's urgency is the upfront queue's
  const up = open.filter((a) => !isRoutine(a)), upNew = up.filter((a) => a.state === "NEW").length, low = open.length - up.length;
  op.hidden = !open.length;
  op.className = "openpill" + (upNew ? " new" : "");
  op.textContent = (up.length ? `${up.length} open alarm${up.length > 1 ? "s" : ""}${upNew ? ` · ${upNew} to acknowledge` : ""}` : "")
    + (low ? `${up.length ? " · " : ""}${low} routine` : "");
}

/* ---------- following across cameras ---------- */
// A handoff is a *possible* match from appearance plus camera layout and walking time, never an identity.
function stepText(st) {
  const other = esc(st.dir === "next" ? st.to_cam_name : st.from_cam_name);
  if (st.walk_s < 0) return `Also in view on ${other}`;
  const s = Math.round(st.walk_s);
  return st.dir === "next" ? `Possibly seen next on ${other}, ${s} s later` : `Possibly arrived from ${other}, ${s} s walk`;
}
const stepAt = (st) => (st.dir === "next" ? st.arrived_at : st.left_at);
// An alarm that stays open on a busy camera can gather dozens of links, mostly the same route again.
// Group them by route (direction + other camera), strongest match first.
function trailGroups(a) {
  const g = new Map();
  for (const st of a.trail || []) {
    const k = `${st.dir}:${st.dir === "next" ? st.to_cam : st.from_cam}`;
    if (!g.has(k)) g.set(k, { dir: st.dir, name: st.dir === "next" ? st.to_cam_name : st.from_cam_name, steps: [] });
    g.get(k).steps.push(st);
  }
  const out = [...g.values()];
  for (const x of out) {
    x.steps.sort((p, q) => new Date(stepAt(p)) - new Date(stepAt(q)));
    x.best = x.steps.reduce((b, st) => (st.similarity > b.similarity ? st : b));
  }
  return out.sort((p, q) => q.best.similarity - p.best.similarity);
}
function groupText(x) {
  if (x.steps.length === 1) return stepText(x.steps[0]);
  return `${x.dir === "next" ? "Possibly seen next on" : "Possibly arrived from"} ${esc(x.name)} · ${x.steps.length} possible links`;
}
function trailLine(a) {  // the card: one line per route, at most two
  const g = trailGroups(a);
  return g.slice(0, 2).map((x) => `<div class="meta trail">${x.dir === "next" ? "→" : "←"} ${groupText(x)}</div>`).join("") +
    (g.length > 2 ? `<div class="meta trail">+ ${g.length - 2} more route${g.length > 3 ? "s" : ""}</div>` : "");
}
function trailFull(a) {
  const t = a.trail || [];
  if (!t.length) return "";
  const groups = trailGroups(a), strongest = [...t].sort((p, q) => q.similarity - p.similarity).slice(0, 3);
  const linked = [...new Set(t.map((st) => st.alarm_id).filter((id) => id && id !== a.alarm_id))];
  const row = (st, img) => `<div class="step${img ? "" : " slim"}">
      ${img ? `<img src="/api/alarms/${a.alarm_id}/trail/${st.handoff_id}.jpg" alt="the other camera's view" onerror="this.style.visibility='hidden'">` : ""}
      <div><div>${stepText(st)}</div><div class="muted">${fmtTime(stepAt(st))} · appearance match ${st.similarity.toFixed(2)}</div></div></div>`;
  const alarmName = (id) => { const x = S.alarms.find((y) => y.alarm_id === id); return x ? `${esc(x.cam_name)}, ${fmtTime(x.raised_at)}` : esc(id); };
  const span = (x) => `${fmtTime(stepAt(x.steps[0])).slice(0, 5)}–${fmtTime(stepAt(x.steps.at(-1))).slice(0, 5)}`;
  return `<div class="trail-box"><div class="k">Followed across cameras · ${t.length} possible link${t.length > 1 ? "s" : ""}</div>
    ${t.length > 1 ? `<div class="routes">${groups.map((x) => `<div>${x.dir === "next" ? "→" : "←"} ${groupText(x)}${x.steps.length > 1
      ? ` <span class="muted">${span(x)}</span>` : ""}</div>`).join("")}</div>
    <div class="sub-k">Strongest matches</div>` : ""}
    ${strongest.map((st) => row(st, true)).join("")}
    ${t.length > strongest.length ? `<details class="trail-all" data-fold="trail"><summary>All ${t.length} links, in time order</summary>
      ${[...t].sort((p, q) => new Date(stepAt(p)) - new Date(stepAt(q))).map((st) => row(st, false)).join("")}</details>` : ""}
    ${linked.length ? `<div class="linked"><span class="muted">Linked alarms</span>${linked.map((id) => `<button class="btn ghost" data-open="${id}">${alarmName(id)}</button>`).join("")}</div>` : ""}
    <p class="hedge">A possible match from clothing and build, camera layout and walking time. Confirm on the video.</p></div>`;
}

/* ---------- triage (advisory; console/ag_console/triage.py) ----------
   A priority with reasons, from where, when and what the person does, never who. Outlined chips, so they
   never read as the filled New / Acknowledged state tags. Label only: the queue keeps its order. */
const TRI_MARK = { Routine: "▽", Review: "◆", Urgent: "▲" };
const triChip = (t) => (t && t.priority
  ? `<span class="tri ${t.priority}" title="Triage (advisory): where, when and what they do; never who">${TRI_MARK[t.priority]} ${t.priority}</span>` : "");
function triSeen(s) {
  if (!s) return "";
  const what = s.person === "yes" ? "a person" : s.person === "no" ? "probably not a person" : "unclear whether this is a person";
  return what + (s.person !== "no" && s.activity ? `, ${esc(s.activity)}` : "");
}
function triageBox(a) {
  const t = a.triage;
  if (!t) return "";
  if (!t.priority) return `<div class="tri-box"><div class="k">Triage</div><p class="muted">${t.status === "error" ? esc(t.error)
    : `<span class="thinking"><i></i><i></i><i></i></span> Assessing where, when and what is happening…`}</p></div>`;
  return `<div class="tri-box ${t.priority}">
    <div class="k">Triage ${triChip(t)}${t.status === "pending" ? `<span class="muted">looking again…</span>` : ""}</div>
    ${t.reasons.length ? `<ul>${t.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : `<p class="muted">No reasons could be stated from the facts.</p>`}
    ${t.check ? `<div class="check">Look for: ${esc(t.check)}</div>` : ""}
    <div class="seen">Vision check: ${triSeen(t.seen)}</div>
    <div class="verdict">${t.verdict ? `You ${t.verdict}d with this triage · ${fmtTime(t.verdict_at)}`
      : `Is this triage right?<button class="btn ghost" data-verdict="agree" data-id="${a.alarm_id}">Agree</button><button class="btn ghost" data-verdict="disagree" data-id="${a.alarm_id}">Disagree</button>`}</div>
    <p class="hedge">Advisory, from where, when and what the person does, never who they are. You decide: triage never acknowledges, clears or hides an alarm.</p>
  </div>`;
}

/* ---------- alarm queue ---------- */
const STATE_LABEL = { NEW: "New", ACKNOWLEDGED: "Acknowledged", CLEARED: "Cleared" };
// alarm.people counts tracked people who entered a zone while the alarm was open, not distinct individuals:
// someone who leaves view and returns, or whose tracking restarts, counts again.
const ENTRIES_TIP = "Each time a tracked person entered a zone while this alarm was open. Someone who leaves view and comes back, or whose tracking restarts, counts again.";
// What was detected, as the triage rule put it at the moment it assessed the alarm (user, 2026-10-29: an alarm
// that needs review is a point in time; what happens in the zone afterwards doesn't change what was seen).
const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : s;
const detected = (a) => a.triage?.priority && a.triage.rule ? cap(a.triage.rule) : "Person in protected zone";
const hasClip = (a) => !!a.clip || (S.clips_here || []).includes(a.alarm_id);
function card(a) {
  const c = h("div", `card ${a.state}`);
  c.dataset.id = a.alarm_id;
  c.innerHTML = `<div class="thumb" style="background-image:url('/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}')"></div>
    <div>
      <div class="tags"><span class="tag ${a.state}">${STATE_LABEL[a.state]}</span>${triChip(a.triage)}</div>
      <div class="t">${esc(a.cam_name)}</div>
      <div class="meta">${esc(a.cam_id.replace("cam", "Cam "))} · ${esc(a.zones.join(", "))}</div>
      <div class="meta what">${esc(detected(a))}</div>
      <div class="mono">Detected ${fmtTime(a.raised_at)}${a.state !== "CLEARED" ? " · " + since(a.raised_at) + " ago" : ""}</div>
      ${a.occupied ? `<div class="meta"><b>${a.inside} ${a.inside === 1 ? "person" : "people"} in the zone now</b></div>` : ""}
      <div class="views">${hasClip(a) ? `<button class="lnk" data-open="${a.alarm_id}" data-tab="clip" title="The camera's own video of the alarm">▶ Play clip</button>` : ""}
        <button class="lnk" data-open="${a.alarm_id}" data-tab="live" title="The camera now">● Live view</button></div>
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

// Triage sorts the queue (user decision 2026-10-26): Urgent and Review lead; a finished Routine folds one level
// down. Anything not yet triaged, or whose triage failed, stays upfront: triage can only lower an alarm once it
// has looked, never by being slow.
const isRoutine = (a) => a.triage?.priority === "Routine";
const TRI_RANK = { Urgent: 0, Review: 1 };
const triRank = (a) => TRI_RANK[a.triage?.priority] ?? 2;
const byUrgency = (x, y) => triRank(x) - triRank(y) || (y.state === "NEW") - (x.state === "NEW")
  || y.occupied - x.occupied || new Date(y.raised_at) - new Date(x.raised_at);
const lastPrio = new Map();  // alarm_id -> priority last rendered, to notice a Routine alarm raised to Review or Urgent
let seenUp = null;  // alarms shown under Needs review at the last render (null: not rendered yet)

// Which group has the focus (user, 2026-10-26): anything in Needs review opens it and folds Routine; an empty
// Needs review folds and Routine opens. Applied when that changes, or when a new alarm needs review, so the
// officer can still open either group by hand in between.
function focusGroups(up, low) {
  const fresh = seenUp === null || up.some((a) => !seenUp.has(a.alarm_id));
  const emptied = seenUp !== null && seenUp.size > 0 && !up.length;
  if (up.length && fresh) { $("#needs-box").open = true; $("#routine-box").open = false; }
  else if (!up.length && (emptied || seenUp === null || !low.length)) {  // nothing open at all: "No open alarms" shows
    $("#needs-box").open = !low.length; $("#routine-box").open = low.length > 0;
  }
  seenUp = new Set(up.map((a) => a.alarm_id));
}

function renderQueue() {
  const open = S.alarms.filter((a) => a.state !== "CLEARED");
  const up = open.filter((a) => !isRoutine(a)).sort(byUrgency), low = open.filter(isRoutine).sort(byUrgency);
  const done = S.alarms.filter((a) => a.state === "CLEARED");
  syncList($("#queue"), up, low.length ? `No alarms need review.<br>${low.length} routine below.` : "No open alarms.<br>Zones are armed on all cameras.");
  focusGroups(up, low);
  $("#count-needs").textContent = up.length;
  syncList($("#routine"), low);
  syncList($("#history"), done);
  const lowNew = low.filter((a) => a.state === "NEW").length;
  $("#routine-box").hidden = !low.length;
  $("#count-routine").textContent = low.length;
  $("#routine-new").textContent = lowNew ? `· ${lowNew} new` : "";
  const n = up.filter((a) => a.state === "NEW").length;
  $("#needs-new").textContent = n ? `· ${n} new` : "";
  $("#count-new").textContent = n; $("#count-new").classList.toggle("hot", n > 0);
  $("#count-ack").textContent = up.length - n;
  $("#count-clear").textContent = done.length;
  for (const a of open) {
    const p = a.triage?.priority;
    if (lastPrio.get(a.alarm_id) === "Routine" && TRI_RANK[p] !== undefined) toast(a, `Raised to ${p}`);
    if (p) lastPrio.set(a.alarm_id, p);
  }
}

/* ---------- popup ---------- */
// No pop-up for a Routine alarm (user, 2026-10-26). The alarm itself never waits: its card and the lit camera
// show at once. Only the pop-up and chime wait for triage's first look (about 10 s), and give up waiting after
// POPUP_WAIT_MS, on a triage error, or as soon as the alarm is Review or Urgent.
const POPUP_WAIT_MS = 20000;
const heldToasts = new Map();  // alarm_id -> when it was raised here
function releaseToasts() {
  for (const [id, t0] of heldToasts) {
    const a = S.alarms.find((x) => x.alarm_id === id), t = a?.triage || {};
    if (!a || a.state !== "NEW" || (t.status === "done" && t.priority === "Routine")) { heldToasts.delete(id); continue; }
    if (TRI_RANK[t.priority] !== undefined || t.status === "error" || Date.now() - t0 > POPUP_WAIT_MS) { heldToasts.delete(id); toast(a); }
  }
}
setInterval(releaseToasts, 1000);

function toast(a, why) {
  const t = h("div", "toast");
  const ms = 10000;
  t.innerHTML = `<img src="/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}" alt="">
    <div>
      <div class="k"><span class="pulse"></span>Alarm · ${esc(a.cam_id.replace("cam", "Cam "))}${a.mode === "ir" ? " · thermal" : ""}</div>
      <div class="h">${why ? `${triChip(a.triage)} ${esc(why)}` : `${a.triage?.priority ? `${triChip(a.triage)} ` : ""}Person in protected zone`}</div>
      <div class="d">${esc(a.cam_name)} — ${esc(a.zones.join(", "))}</div>
      <div class="m">Raised ${fmtTime(a.raised_at)}</div>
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
// The alarm view: what was recorded and the camera now, one click apart (user, 2026-10-29). An alarm that
// needs review opens on its clip when there is one; otherwise, and for a camera, on the live picture.
let modalTab = "live";
function openModal({ cam, alarm, tab }) {
  modalAlarm = alarm || null;
  modalCam = cam || S.alarms.find((a) => a.alarm_id === alarm)?.cam_id;
  const c = S.cameras.find((x) => x.cam === modalCam); if (!c) return;
  const al = alarm && S.alarms.find((a) => a.alarm_id === alarm);
  modalTab = tab || (al && hasClip(al) && !isRoutine(al) ? "clip" : "live");
  const body = $("#modal-body");
  body.innerHTML = "";
  const left = body.appendChild(h("div", "mleft"));
  left.appendChild(h("div", "mtabs")).id = "modal-tabs";
  const t = makeTile(c, true); t.id = "modal-tile"; left.appendChild(t);
  left.appendChild(h("div", "mclip")).id = "modal-clip";
  // The side panel is redrawn on every push, except the clip slot: a redraw would restart a playing clip
  const side = body.appendChild(h("div", "side")); side.id = "modal-side";
  for (const id of ["modal-top", "modal-bottom"]) side.appendChild(h("div")).id = id;
  $("#modal").hidden = false;
  renderModal();
}
// The alarm's stored clip (clips.py): kept for alarms that need review, read back from the data lake on play.
// Redrawn only when the alarm or its clip changes, so a clip keeps playing while the alarm updates.
// The clip plays from the site's memory while the site still holds it (cut, or waiting for the link), else from
// the data lake. Redrawn only when the alarm or its clip changes, so a clip keeps playing while the alarm updates.
function renderClip(a) {
  const box = $("#modal-clip"), tabs = $("#modal-tabs"); if (!box || !tabs) return;
  const ready = !!a && hasClip(a), key = a ? `${a.alarm_id}:${ready}:${a.clip ? 1 : 0}` : "";
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  if (!a) { tabs.innerHTML = ""; modalTab = "live"; box.innerHTML = ""; showModalTab(); return; }
  const span = a.clip ? `${a.clip.seconds} s from ${fmtTime(a.clip.start)}` : "";
  const notYet = Date.now() - new Date(a.raised_at) < 60000
    ? "The clip is cut about 15 s after the alarm: it covers 5 s before to 15 s after."
    : "No clip for this alarm: clips are kept for alarms that need review.";
  tabs.innerHTML = `<button class="${modalTab === "clip" ? "on" : ""}" data-mtab="clip" ${ready ? "" : "disabled"} title="${ready ? "" : esc(notYet)}">▶ Recorded clip${span ? ` <span>${span}</span>` : ""}</button>
    <button class="${modalTab === "live" ? "on" : ""}" data-mtab="live">● Live now</button>`;
  box.innerHTML = ready ? `<video controls preload="metadata" playsinline poster="/api/alarms/${a.alarm_id}/crop.jpg" src="/api/alarms/${a.alarm_id}/clip.mp4"></video>
    <div class="clip-f">${a.clip ? "Kept in the data lake as evidence." : "Held at this site; it goes to the data lake when the alarm needs review and the link allows."} Detected ${fmtTime(a.raised_at)}.</div>`
    : `<p class="muted">${esc(notYet)}</p>`;
  if (!ready && modalTab === "clip") modalTab = "live";
  showModalTab();
}
function showModalTab() {
  const tile = $("#modal-tile"), box = $("#modal-clip"); if (!tile || !box) return;
  tile.hidden = modalTab !== "live"; box.hidden = modalTab !== "clip";
  for (const b of document.querySelectorAll("#modal-tabs [data-mtab]")) b.classList.toggle("on", b.dataset.mtab === modalTab);
  if (modalTab === "live") box.querySelector("video")?.pause();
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
  const side = $("#modal-side"), top = $("#modal-top"), bottom = $("#modal-bottom");
  const rows = (pairs) => pairs.map(([k, v]) => `<div class="row"><span>${k}</span><span>${v}</span></div>`).join("");
  // engineering numbers stay one click away, folded; the re-render every push keeps each fold as it was
  const folds = new Set([...side.querySelectorAll("details[data-fold][open]")].map((d) => d.dataset.fold));
  const reopen = () => folds.forEach((f) => { const d = side.querySelector(`details[data-fold="${f}"]`); if (d) d.open = true; });
  const tech = (pairs) => `<details class="tech" data-fold="tech"><summary>Technical</summary>${rows(pairs)}</details>`;
  renderClip(a);
  if (!a) {
    bottom.innerHTML = "";
    top.innerHTML = `<h3>${esc(c.name)}</h3>${rows([["Camera", c.cam.replace("cam", "Cam ")], ["Picture", c.mode === "ir" ? "Thermal" : "Day"],
      ["Zones",(c.zones || []).map((z) => esc(z.name)).join(", ") || "none"]])}
      <p class="hedge">No open alarm on this camera.</p>
      ${tech([["Frame rate", `${c.fps} fps`], ["Person detector", `${c.det_ms} ms per frame`]])}`;
    reopen();
    return;
  }
  top.innerHTML = `<h3>Zone alarm <span class="tag ${a.state}">${STATE_LABEL[a.state]}</span></h3>
    <div class="acts">
      ${a.state === "NEW" ? `<button class="btn primary" data-act="ack" data-id="${a.alarm_id}">Acknowledge</button>` : ""}
      ${a.state !== "CLEARED" ? `<button class="btn warn" data-act="clear" data-id="${a.alarm_id}">Clear</button>` : ""}
    </div>
    <p class="what-big">${esc(detected(a))}</p>
    ${rows([["Camera", `${a.cam_id.replace("cam", "Cam ")} · ${esc(a.cam_name)}`], ["Zone", esc(a.zones.join(", "))],
      ["Detected", fmtTime(a.raised_at)], ...(a.triage?.at && a.triage.priority ? [["Assessed", fmtTime(a.triage.at)]] : []),
      ["In the zone now", a.inside ? `${a.inside} ${a.inside === 1 ? "person" : "people"}` : "nobody"]])}
    ${a.triage?.later ? `<p class="later">A later look at ${fmtTime(a.triage.later.at)} found ${esc(a.triage.later.rule)}. The ${esc(a.triage.priority)} assessment stands: it is about the moment it was made.</p>` : ""}
    ${triageBox(a)}
    <img class="crop" src="/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}" alt="best view of the person">
    ${trailFull(a)}
    <p class="hedge">${a.mode === "ir" ? "Thermal camera: clothing colour is not observable and is reported as unknown." : "Clothing description: not available in this demo."} The system describes; it never identifies.</p>`;
  bottom.innerHTML = `<div class="audit">${a.audit.map((x) => `<div><span class="at">${fmtTime(x.at)}</span><span>${esc(x.action)} · ${esc(x.by)}${x.note ? " — " + esc(x.note) : ""}</span></div>`).join("")}</div>
    ${tech([["Alarm", a.alarm_id], ["Incident", esc(a.incident_id)], [`<span title="${ENTRIES_TIP}">Zone entries since raised ⓘ</span>`, a.people], ["Alarm latency", `${a.latency_s.toFixed(2)} s`], ["Confidence", a.score.toFixed(2)], ["Height in frame", `${a.box_h_px} px`],
      ...(a.triage?.priority ? [["Triage", `run ${a.triage.runs} · ${(a.triage.ms / 1000).toFixed(1)} s${a.triage.prior && a.triage.prior !== a.triage.priority ? ` · was ${a.triage.prior}` : ""}`],
        ...(a.triage.notes || []).map((n) => ["Triage check", esc(n)])] : [])])}`;
  reopen();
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
  const v = e.target.closest("[data-verdict]");
  if (v) {
    e.stopPropagation(); v.disabled = true;
    await fetch(`/api/alarms/${v.dataset.id}/triage/${v.dataset.verdict}`, { method: "POST" }).catch(() => {});
    return;
  }
  const o = e.target.closest("[data-open]");
  if (o) { e.stopPropagation(); openModal({ alarm: o.dataset.open, tab: o.dataset.tab }); return; }
  const tb = e.target.closest("[data-mtab]");
  if (tb) { e.stopPropagation(); if (!tb.disabled) { modalTab = tb.dataset.mtab; showModalTab(); } return; }
  const cardEl = e.target.closest(".card");
  if (cardEl) openModal({ alarm: cardEl.dataset.id });
}, true);

/* ---------- state ---------- */
function apply(next) {
  const hadCams = S.cameras.length;
  S = next;
  if (S.cameras.length && (!hadCams || S.cameras.length !== tiles.size)) buildWall();
  for (const a of S.alarms) {
    if (!known.has(a.alarm_id)) {
      known.add(a.alarm_id);
      if (!firstState && a.state === "NEW") { if (TRIAGE_ON) heldToasts.set(a.alarm_id, Date.now()); else toast(a); }
    }
  }
  firstState = false;
  renderWall(); renderQueue(); renderModal();
}

async function start() {
  try { const c = await (await fetch("/api/config")).json(); VISION = c.vision_url.replace(/\/$/, ""); TRIAGE_ON = !!c.triage; SITE = c.site || null; } catch {}
  if (SITE) {  // name the site, so two site consoles side by side can't be confused
    $(".brand .sub").textContent = SITE.name;
    document.title = `Argus · ${SITE.name}`;
  }
  setView(store.get("ag-view", "console"));
  try { apply(await (await fetch("/api/state")).json()); } catch {}
  const es = new EventSource("/api/stream");
  es.onmessage = (m) => apply(JSON.parse(m.data));
  es.onerror = () => { S.system.bus = false; renderSystem(); };
}
// after every script has run: a fast /api/config could otherwise open a stored view before its script (stack.js) loads
document.addEventListener("DOMContentLoaded", start);
