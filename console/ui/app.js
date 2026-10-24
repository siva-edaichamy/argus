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
   2026-10-24). The mouse over either pane pauses it. Someone in a protected zone: that camera takes the
   centre and stays (several side by side), held 8 s after they leave so it doesn't bounce. Each camera
   has exactly one tile (one feed) that moves between the panes. */
const HOLD_MS = 8000, PATROL_MS = 12000, SLIDE_MS = 1200, FADE_MS = 650;
const patrol = { cam: null, next: Date.now() + PATROL_MS, busy: false, swap: false, timers: [] };

const zoneAt = {};
function isActive(c) {
  if (S.occupied[c.cam]) zoneAt[c.cam] = Date.now();
  return Date.now() - (zoneAt[c.cam] || 0) < HOLD_MS;
}
// Cameras for the centre: everyone in a zone now; else the one someone left most recently (within 8 s).
function focusCams() {
  const active = S.cameras.filter(isActive), lit = active.filter((c) => S.occupied[c.cam]);
  if (lit.length) return lit.map((c) => c.cam);
  return active.sort((a, b) => zoneAt[b.cam] - zoneAt[a.cam]).slice(0, 1).map((c) => c.cam);
}

function layoutTiles() {
  const wall = $("#wall"), reel = $("#reel");
  if (!tiles.size) return;
  if (gridOn) {
    finishStep();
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
  const centre = new Set(focus.length ? focus : [patrol.cam]);
  for (const c of S.cameras) {
    const t = tiles.get(c.cam);
    if (centre.has(c.cam)) { if (t.parentNode !== wall) wall.appendChild(t); t.classList.add("front"); }
    else if (t.parentNode !== reel) { t.classList.remove("front"); reel.appendChild(t); }
  }
  wall.classList.toggle("multi", centre.size > 1);
  wall.style.setProperty("--n", Math.min(centre.size, 2));
  const lit = focus.filter((id) => S.occupied[id]);
  $("#stage-title").textContent = focus.length ? "Person in zone" : "Patrol";
  $("#stage-title").classList.toggle("crit", focus.length > 0);
  $("#stage-sub").textContent = lit.length > 1 ? `${lit.length} cameras` : focus.length && !lit.length ? "just left the zone" : focus.length ? "" : "zones clear";
  $("#strip-title").textContent = focus.length ? "Other cameras" : "Up next";
  const empty = reel.querySelector(".strip-empty");
  if (!reel.querySelector(".tile") && !empty) reel.appendChild(h("div", "strip-empty", "Every camera has someone in a protected zone."));
  if (reel.querySelector(".tile") && empty) empty.remove();
}

// One patrol step: the column slides up one tile; when quiet, its top camera fades into the centre and the
// centre camera goes to the bottom of the column.
let hoverPause = false;
for (const sel of ["#strip-view", "#wall"]) {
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
  chip.classList.toggle("ok", !problems.length); chip.classList.toggle("bad", problems.length > 0);
  $("span", chip).textContent = problems[0] || "System OK";
  chip.title = `${live}/${n} cameras live · person detector ${det} per frame · event bus ${S.system.bus ? "connected" : "offline"}\nClick for how it works`;
}
$("#chip-sys").onclick = () => setView("stack");

function tileState(t, cam) {
  const open = S.alarms.find((a) => a.cam_id === cam.cam && a.state === "NEW");
  const lit = !!S.occupied[cam.cam];
  t.classList.toggle("lit", lit);
  t.classList.toggle("pending", !!open);
  t.classList.toggle("stale", cam.state !== "live");
  const ar = camAspect(cam), zv = `${cam.zones_version}:${ar}`;  // the picture's shape arrives with its first frame
  if (t.dataset.zv !== zv) { t.style.setProperty("--ar", ar); $(".zones", t).innerHTML = zoneMarkup(cam.zones, { ar }); t.dataset.zv = zv; }
  // hold the highlight briefly: one missed detection frame shouldn't make the tile flicker
  const n = cam.state === "live" ? cam.tracks || 0 : 0, hold = (seenAt[cam.cam] ||= { at: 0, n: 0 });
  if (n > 0) { hold.at = Date.now(); hold.n = n; }
  const seen = Date.now() - hold.at < 1500;
  t.classList.toggle("seen", seen);
  if (seen) $(".people span", t).textContent = `${hold.n} ${hold.n === 1 ? "person" : "people"} in view`;
  const a = S.alarms.find((x) => x.alarm_id === S.occupied[cam.cam]);
  $(".banner-text", t).textContent = a ? `Person in zone · ${a.zones.join(", ")}${a.inside > 1 ? ` · ${a.inside}` : ""}` : "Person in zone";
}

function renderWall() {
  for (const cam of S.cameras) { const t = tiles.get(cam.cam); if (t) tileState(t, cam); }
  if (currentView === "console") layoutTiles();
  renderSystem();
  if (window.dashLive) window.dashLive();
  if (window.stackLive) window.stackLive();
  // posture
  const p = $("#posture"), occ = Object.keys(S.occupied).length, nnew = S.alarms.filter((a) => a.state === "NEW").length;
  p.className = "posture" + (occ ? " alarm" : nnew ? " pending" : "");
  $(".posture-text", p).textContent = occ ? `Intrusion · ${occ} camera${occ > 1 ? "s" : ""}` : nnew ? `${nnew} alarm${nnew > 1 ? "s" : ""} to review` : "Perimeter secure";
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
const STATE_LABEL = { NEW: "New", ACKNOWLEDGED: "Acknowledged", CLEARED: "Cleared" };
const people = (n) => `${n} ${n > 1 ? "people" : "person"}`;
function card(a) {
  const c = h("div", `card ${a.state}`);
  c.dataset.id = a.alarm_id;
  c.innerHTML = `<div class="thumb" style="background-image:url('/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}')"></div>
    <div>
      <div class="tags"><span class="tag ${a.state}">${STATE_LABEL[a.state]}</span>${a.occupied ? `<span class="tag in">in zone</span>` : ""}</div>
      <div class="t">${esc(a.cam_name)}</div>
      <div class="meta">${esc(a.cam_id.replace("cam", "Cam "))} · person detected</div>
      <div class="meta">${esc(a.zones.join(", "))} · ${people(a.people)}</div>
      <div class="mono">${fmtTime(a.raised_at)}${a.occupied ? " · in zone " + since(a.raised_at) : ""}</div>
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
      <div class="m">${fmtTime(a.raised_at)} · ${people(a.people)}</div>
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
  // engineering numbers stay one click away, folded; the re-render every push keeps the fold as it was
  const tech = (pairs) => `<details class="tech"${side.querySelector(".tech")?.open ? " open" : ""}><summary>Technical</summary>${rows(pairs)}</details>`;
  if (!a) {
    side.innerHTML = `<h3>${esc(c.name)}</h3>${rows([["Camera", c.cam.replace("cam", "Cam ")], ["Picture", c.mode === "ir" ? "Thermal" : "Day"],
      ["People in view", c.tracks], ["Zones", (c.zones || []).map((z) => esc(z.name)).join(", ") || "none"]])}
      <p class="hedge">No open alarm on this camera.</p>
      ${tech([["Frame rate", `${c.fps} fps`], ["Person detector", `${c.det_ms} ms per frame`]])}`;
    return;
  }
  side.innerHTML = `<h3>Person detected <span class="tag ${a.state}">${STATE_LABEL[a.state]}</span></h3>
    <div class="acts">
      ${a.state === "NEW" ? `<button class="btn primary" data-act="ack" data-id="${a.alarm_id}">Acknowledge</button>` : ""}
      ${a.state !== "CLEARED" ? `<button class="btn warn" data-act="clear" data-id="${a.alarm_id}">Clear</button>` : ""}
    </div>
    ${rows([["Camera", `${a.cam_id.replace("cam", "Cam ")} · ${esc(a.cam_name)}`], ["Zone", esc(a.zones.join(", "))],
      ["Raised", fmtTime(a.raised_at)], ["People", a.people], ["In zone now", a.inside]])}
    <img class="crop" src="/api/alarms/${a.alarm_id}/crop.jpg?v=${a.score}" alt="best view of the person">
    ${trailFull(a)}
    <p class="hedge">${a.mode === "ir" ? "Thermal camera: clothing colour is not observable and is reported as unknown." : "Appearance description is added by the description step (not yet enabled)."} The system describes; it never identifies.</p>
    <div class="audit">${a.audit.map((x) => `<div><span class="at">${fmtTime(x.at)}</span><span>${esc(x.action)} · ${esc(x.by)}${x.note ? " — " + esc(x.note) : ""}</span></div>`).join("")}</div>
    ${tech([["Alarm", a.alarm_id], ["Alarm latency", `${a.latency_s.toFixed(2)} s`], ["Confidence", a.score.toFixed(2)], ["Height in frame", `${a.box_h_px} px`]])}`;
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
  es.onerror = () => { S.system.bus = false; renderSystem(); };
}
start();
