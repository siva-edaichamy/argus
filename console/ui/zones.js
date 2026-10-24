// Zone editor: draw areas, tripwires and exclusions per camera; edit shared policies; apply a policy
// to many cameras. Saves to ag-console (Greenplum, audited), which publishes to ag-vision live.
"use strict";

const Z = { data: null, cam: null, sel: null, draft: null, mode: "select", drawing: [], policySel: null, msg: "", poll: null };
const KIND_LABEL = { area: "Area", tripwire: "Tripwire", exclusion: "Exclusion" };
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const zedFrame = $("#zed-frame");

window.zedShow = async () => {
  Z.cam ||= S.cameras[0]?.cam || "cam1";
  await loadZones();
  selectCam(Z.cam);
};

async function loadZones() {
  try {
    const r = await fetch("/api/zones");
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    Z.data = await r.json();
  } catch (e) { Z.data = null; $("#zed-status").innerHTML = `<span class="wait">Couldn't load zones: ${esc(e.message)}</span>`; }
}

const camZones = (cam = Z.cam) => (Z.data?.zones || []).filter((z) => z.cam_id === cam);
const policy = (id) => (Z.data?.policies || []).find((p) => p.policy_id === id);

function policySummary(p) {
  if (!p) return "";
  const s = p.schedule || {};
  const when = s.mode === "window" ? `${s.start}–${s.end}${(s.days || []).length < 7 ? " · " + s.days.map((d) => DAYS[d]).join(" ") : ""}` : "always armed";
  const extra = [p.dwell_s ? `alarm after ${p.dwell_s} s` : "", p.min_height_px ? `people ≥ ${p.min_height_px} px` : "", p.min_score ? `confidence ≥ ${p.min_score}` : ""].filter(Boolean);
  return [when, ...extra].join(" · ");
}

/* ---------- camera list ---------- */
function renderCams() {
  const cfgV = Z.data?.version;
  $("#zed-cams").innerHTML = S.cameras.map((c) => {
    const n = camZones(c.cam).length, applied = Z.data?.applied?.[c.cam] === cfgV;
    return `<button class="zed-cam ${c.cam === Z.cam ? "on" : ""}" data-zcam="${c.cam}">
      <div class="th"><img src="${VISION}/cams/${c.cam}/snapshot.jpg?t=${Date.now()}" alt=""><svg class="zones" viewBox="0 0 1 1" preserveAspectRatio="none">${zoneMarkup(camZones(c.cam).filter((z) => z.enabled))}</svg></div>
      <div class="nm"><span class="cam-id">${c.cam.replace("cam", "CAM ")}</span>${n} zone${n === 1 ? "" : "s"}<small title="${applied ? "running in ag-vision" : "waiting for ag-vision"}">${applied ? "✓ live" : "…"}</small></div>
    </button>`;
  }).join("");
}
$("#zed-cams").addEventListener("click", (e) => { const b = e.target.closest("[data-zcam]"); if (b) selectCam(b.dataset.zcam); });

function selectCam(cam) {
  Z.cam = cam; Z.sel = null; Z.draft = null; Z.drawing = []; setMode("select");
  feed($("#zed-img"), cam, true);  // pulled frame by frame like the wall, through the console
  zedFrame.style.setProperty("--ar", camAspect(S.cameras.find((c) => c.cam === cam)));
  renderAll();
}

function renderAll() { renderCams(); renderCanvas(); renderForm(); renderPolicies(); renderAudit(); renderStatus(); }

/* ---------- drawing ---------- */
function setMode(m) {
  Z.mode = m; Z.drawing = [];
  for (const b of $("#zed-tools").querySelectorAll("[data-mode]")) b.classList.toggle("on", b.dataset.mode === m);
  zedFrame.classList.toggle("select", m === "select");
  $("#zed-hint").textContent = {
    select: "Click a zone to edit it. Drag its points to reshape.",
    area: "Click to add points around the protected ground. Click the first point or press Enter to close.",
    tripwire: "Click two points along the fence. The arrow shows the protected side; flip it in the panel.",
    exclusion: "Outline an area that must never alarm (a tree, a public sidewalk). Click the first point or press Enter.",
  }[m];
  renderCanvas();
}
$("#zed-tools").addEventListener("click", (e) => { const b = e.target.closest("[data-mode]"); if (b) { if (Z.draft && Z.sel === "new") discard(); setMode(b.dataset.mode); } });

function pt(e) {
  const r = zedFrame.getBoundingClientRect();
  return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))].map((v) => +v.toFixed(4));
}

zedFrame.addEventListener("click", (e) => {
  if (Z.dragging) return;
  if (Z.mode === "select") {
    const hit = e.target.closest("[data-zone]");
    if (hit && hit.dataset.zone !== "draft") editZone(hit.dataset.zone);
    return;
  }
  const p = pt(e), d = Z.drawing;
  if (Z.mode !== "tripwire" && d.length >= 3) {
    const r = zedFrame.getBoundingClientRect(), [fx, fy] = d[0];
    if (Math.hypot((p[0] - fx) * r.width, (p[1] - fy) * r.height) < 14) return finishDrawing();
  }
  d.push(p);
  if (Z.mode === "tripwire" && d.length === 2) return finishDrawing();
  renderCanvas();
});

document.addEventListener("keydown", (e) => {
  if ($("#zed").hidden || e.target.matches("input, select, textarea")) return;
  if (e.key === "Enter" && Z.mode !== "select" && Z.drawing.length >= 3) finishDrawing();
  if (e.key === "Escape") { if (Z.drawing.length) { Z.drawing = []; renderCanvas(); } else setMode("select"); }
  if (e.key === "Backspace" && Z.drawing.length) { Z.drawing.pop(); renderCanvas(); e.preventDefault(); }
});

function finishDrawing() {
  const kind = Z.mode, n = camZones().filter((z) => z.kind === kind).length + 1;
  Z.draft = { kind, points: Z.drawing.slice(), direction: 1, enabled: true,
              name: kind === "tripwire" ? `Fence line ${n}` : kind === "exclusion" ? `Exclusion ${n}` : `Protected area ${n}`,
              policy_id: kind === "exclusion" ? null : (Z.data?.policies || [])[0]?.policy_id };
  Z.sel = "new"; Z.drawing = []; Z.msg = "";
  setMode("select");
  renderForm();
}

function editZone(id) {
  const z = camZones().find((x) => x.zone_id === id); if (!z) return;
  Z.sel = id; Z.msg = ""; Z.confirmDel = false;
  Z.draft = { kind: z.kind, points: z.points.map((p) => p.slice()), direction: z.direction, enabled: z.enabled, name: z.name, policy_id: z.policy_id };
  renderCanvas(); renderForm();
}

function renderCanvas() {
  const others = camZones().filter((z) => z.zone_id !== Z.sel);
  const ar = camAspect(S.cameras.find((c) => c.cam === Z.cam));
  let svg = zoneMarkup(others.map((z) => ({ ...z, id: z.zone_id })), { ar });
  if (Z.draft) svg += zoneMarkup([{ ...Z.draft, id: Z.sel === "new" ? "draft" : Z.sel }], { sel: Z.sel === "new" ? "draft" : Z.sel, ar });
  if (Z.drawing.length) {
    const pts = Z.drawing.map(([x, y]) => `${x},${y}`).join(" ");
    svg += Z.mode === "tripwire" || Z.drawing.length < 3 ? `<polyline class="draft" points="${pts}" fill="none"/>` : `<polygon class="draft" points="${pts}"/>`;
  }
  $("#zed-svg").innerHTML = svg;
  const handles = Z.drawing.length ? Z.drawing : Z.draft ? Z.draft.points : [];
  $("#zed-handles").innerHTML = handles.map(([x, y], i) => `<i data-h="${i}" class="${i === 0 && Z.drawing.length ? "first" : ""}" style="left:${x * 100}%;top:${y * 100}%"></i>`).join("");
}

// drag a point of the zone being edited
$("#zed-handles").addEventListener("pointerdown", (e) => {
  const h = e.target.closest("[data-h]"); if (!h || !Z.draft || Z.drawing.length) return;
  e.preventDefault(); e.stopPropagation();
  const i = +h.dataset.h;
  const move = (ev) => { Z.draft.points[i] = pt(ev); Z.dirty = true; renderCanvas(); };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); setTimeout(() => { Z.dragging = false; }, 0); renderForm(); };
  Z.dragging = true;
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
});

/* ---------- zone form ---------- */
function renderForm() {
  const f = $("#zed-form"), list = camZones(), cam = S.cameras.find((c) => c.cam === Z.cam);
  const items = list.map((z) => `<button data-zsel="${z.zone_id}" class="${Z.sel === z.zone_id ? "on" : ""}"><span class="k ${z.kind}">${KIND_LABEL[z.kind]}</span>${esc(z.name)}
    <small>${z.enabled ? esc(policy(z.policy_id)?.name || (z.kind === "exclusion" ? "never alarms" : "")) : "off"}</small></button>`).join("");
  let body = "";
  if (Z.draft) {
    const d = Z.draft, pols = Z.data?.policies || [];
    body = `<div class="fld">Name<input type="text" id="zf-name" maxlength="60" value="${esc(d.name)}"></div>
      <div class="fld">Kind<div style="color:var(--on-ground);font-size:13.5px">${KIND_LABEL[d.kind]}${d.kind === "tripwire" ? " · alarms when someone crosses toward the arrow" : d.kind === "exclusion" ? " · people here are ignored" : " · alarms after someone stays inside"}</div></div>
      ${d.kind !== "exclusion" ? `<div class="fld">Schedule &amp; sensitivity<select id="zf-policy">${pols.map((p) => `<option value="${p.policy_id}" ${p.policy_id === d.policy_id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
        <span>${esc(policySummary(policy(d.policy_id)))}</span></div>` : ""}
      ${d.kind === "tripwire" ? `<div class="acts" style="margin-bottom:10px"><button class="btn ghost" id="zf-flip">⇅ Flip protected side</button></div>` : ""}
      <label class="chk"><input type="checkbox" id="zf-enabled" ${d.enabled ? "checked" : ""}> Armed (uncheck to switch this zone off)</label>
      <div class="acts"><button class="btn gold" id="zf-save">${Z.sel === "new" ? "Create zone" : "Save changes"}</button>
        <button class="btn ghost" id="zf-discard">${Z.sel === "new" ? "Discard" : "Revert"}</button>
        ${Z.sel !== "new" ? `<button class="btn danger" id="zf-delete">${Z.confirmDel ? "Confirm delete" : "Delete"}</button>` : ""}</div>`;
  } else {
    body = `<p class="note" style="margin:0">Choose a zone to edit, or use <b>+ Area</b>, <b>+ Tripwire</b> or <b>+ Exclusion</b> to draw one on ${esc(cam?.name || Z.cam)}.</p>`;
  }
  f.innerHTML = `<h3>Zones · ${esc(cam?.name || Z.cam)}</h3><div class="zlist">${items || `<span class="note">No zones on this camera yet.</span>`}</div>${body}
    ${Z.msg ? `<div class="msgline ${Z.msg.startsWith("!") ? "err" : "ok"}">${esc(Z.msg.replace(/^!/, ""))}</div>` : ""}`;
}

$("#zed-form").addEventListener("click", async (e) => {
  const sel = e.target.closest("[data-zsel]"); if (sel) return editZone(sel.dataset.zsel);
  const id = e.target.id;
  if (id === "zf-flip") { Z.draft.direction *= -1; renderCanvas(); }
  if (id === "zf-discard") discard();
  if (id === "zf-save") saveZone();
  if (id === "zf-delete") { if (Z.confirmDel) deleteZone(); else { Z.confirmDel = true; renderForm(); } }
});
$("#zed-form").addEventListener("input", (e) => {
  if (!Z.draft) return;
  if (e.target.id === "zf-name") Z.draft.name = e.target.value;
  if (e.target.id === "zf-policy") { Z.draft.policy_id = e.target.value; renderForm(); }
  if (e.target.id === "zf-enabled") Z.draft.enabled = e.target.checked;
});

function discard() { Z.draft = null; Z.sel = null; Z.msg = ""; renderCanvas(); renderForm(); }

async function send(method, url, body) {
  const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.detail || r.statusText);
  return d;
}

async function saveZone() {
  const d = Z.draft, isNew = Z.sel === "new";
  try {
    const out = await send(isNew ? "POST" : "PUT", isNew ? `/api/zones/${Z.cam}` : `/api/zones/${Z.cam}/${Z.sel}`, d);
    const msg = `${isNew ? "Created" : "Saved"} “${out.name}”. Sending to the camera…`;
    await loadZones(); editZone(out.zone_id); Z.msg = msg; renderAll(); watchApplied();
  } catch (e) { Z.msg = "!" + e.message; renderForm(); }
}

async function deleteZone() {
  try {
    await send("DELETE", `/api/zones/${Z.cam}/${Z.sel}`);
    Z.msg = "Zone deleted. Sending to the camera…"; Z.draft = null; Z.sel = null; Z.confirmDel = false;
    await loadZones(); renderAll(); watchApplied();
  } catch (e) { Z.msg = "!" + e.message; renderForm(); }
}

/* ---------- policies ---------- */
function renderPolicies() {
  const pols = Z.data?.policies || [], zones = Z.data?.zones || [];
  const p = Z.policySel === "new" ? { policy_id: null, name: "New schedule", schedule: { mode: "always" }, dwell_s: 1, min_height_px: 0, min_score: 0 } : policy(Z.policySel);
  const usedBy = (id) => zones.filter((z) => z.policy_id === id);
  let form = "";
  if (p) {
    const s = p.schedule || { mode: "always" }, days = s.days || [0, 1, 2, 3, 4, 5, 6];
    form = `<div style="border-top:1px solid var(--glass-sep);margin-top:10px;padding-top:10px">
      <div class="fld">Name<input type="text" id="pf-name" maxlength="60" value="${esc(p.name)}"></div>
      <div class="fld">Armed<select id="pf-mode"><option value="always" ${s.mode !== "window" ? "selected" : ""}>Always</option><option value="window" ${s.mode === "window" ? "selected" : ""}>On a schedule</option></select></div>
      <div id="pf-window" ${s.mode === "window" ? "" : "hidden"}>
        <div class="row2"><div class="fld">From<input type="time" id="pf-start" value="${s.start || "18:00"}"></div><div class="fld">Until<input type="time" id="pf-end" value="${s.end || "06:00"}"></div></div>
        <div class="fld">Days<div class="days">${DAYS.map((d, i) => `<label><input type="checkbox" class="pf-day" value="${i}" ${days.includes(i) ? "checked" : ""}><span>${d}</span></label>`).join("")}</div></div>
      </div>
      <div class="fld">Seconds inside before the alarm<input type="number" id="pf-dwell" min="0" max="60" step="0.5" value="${p.dwell_s}"></div>
      <details class="adv"${p.min_height_px || p.min_score ? " open" : ""}><summary>Advanced</summary>
        <div class="row2"><div class="fld">Ignore people shorter than (px)<input type="number" id="pf-minh" min="0" max="480" step="5" value="${p.min_height_px}"></div>
        <div class="fld">Minimum detector confidence<input type="number" id="pf-mins" min="0" max="1" step="0.05" value="${p.min_score}"></div></div></details>
      <div class="acts"><button class="btn gold" id="pf-save">${p.policy_id ? "Save" : "Create"}</button><button class="btn ghost" id="pf-cancel">Close</button></div>
      ${p.policy_id ? `<div class="fld" style="margin-top:12px">Use it for every area and tripwire on these cameras
        <div class="camchecks">${S.cameras.map((c) => `<label><input type="checkbox" class="pf-cam" value="${c.cam}"><span>${c.cam.replace("cam", "CAM ")}</span></label>`).join("")}</div>
        <div class="acts"><button class="btn ghost" id="pf-apply">Apply to selected cameras</button></div></div>
        <p class="note">Editing this changes ${usedBy(p.policy_id).length} zone${usedBy(p.policy_id).length === 1 ? "" : "s"} on ${new Set(usedBy(p.policy_id).map((z) => z.cam_id)).size} camera(s) at once.</p>` : ""}
      ${Z.pmsg ? `<div class="msgline ${Z.pmsg.startsWith("!") ? "err" : "ok"}">${esc(Z.pmsg.replace(/^!/, ""))}</div>` : ""}
    </div>`;
  }
  $("#zed-policies").innerHTML = `<h3>Schedules &amp; sensitivity <span class="legend"><a href="#" id="pf-new" style="color:var(--dos-gold);text-decoration:none">+ New</a></span></h3>
    <div class="plist">${pols.map((x) => { const u = usedBy(x.policy_id); return `<div class="p ${x.policy_id === Z.policySel ? "on" : ""}" data-psel="${x.policy_id}">
      <b>${esc(x.name)}</b><div>${esc(policySummary(x))}</div><div>${u.length} zone${u.length === 1 ? "" : "s"}${u.length ? " · " + [...new Set(u.map((z) => z.cam_id))].join(", ") : ""}</div></div>`; }).join("")}</div>${form}`;
}

$("#zed-policies").addEventListener("click", async (e) => {
  const sel = e.target.closest("[data-psel]"); if (sel) { Z.policySel = sel.dataset.psel; Z.pmsg = ""; return renderPolicies(); }
  if (e.target.id === "pf-new") { e.preventDefault(); Z.policySel = "new"; Z.pmsg = ""; return renderPolicies(); }
  if (e.target.id === "pf-cancel") { Z.policySel = null; return renderPolicies(); }
  if (e.target.id === "pf-save") return savePolicy();
  if (e.target.id === "pf-apply") return applyPolicy();
});
$("#zed-policies").addEventListener("change", (e) => { if (e.target.id === "pf-mode") $("#pf-window").hidden = e.target.value !== "window"; });

function policyBody() {
  const mode = $("#pf-mode").value;
  return { name: $("#pf-name").value, dwell_s: +$("#pf-dwell").value, min_height_px: +$("#pf-minh").value, min_score: +$("#pf-mins").value,
           schedule: mode === "window" ? { mode, start: $("#pf-start").value, end: $("#pf-end").value,
                                           days: [...document.querySelectorAll(".pf-day:checked")].map((x) => +x.value) } : { mode } };
}

async function savePolicy() {
  try {
    const isNew = Z.policySel === "new";
    const out = await send(isNew ? "POST" : "PUT", isNew ? "/api/policies" : `/api/policies/${Z.policySel}`, policyBody());
    Z.policySel = out.policy_id; Z.pmsg = `Saved. Every zone using “${out.name}” now follows it.`;
    await loadZones(); renderAll(); watchApplied();
  } catch (e) { Z.pmsg = "!" + e.message; renderPolicies(); }
}

async function applyPolicy() {
  const cams = [...document.querySelectorAll(".pf-cam:checked")].map((x) => x.value);
  try {
    const out = await send("POST", `/api/policies/${Z.policySel}/apply`, { cam_ids: cams });
    Z.pmsg = `Applied to ${cams.length} camera(s): ${out.zones_changed} zone(s) changed.`;
    await loadZones(); renderAll(); watchApplied();
  } catch (e) { Z.pmsg = "!" + e.message; renderPolicies(); }
}

/* ---------- audit + applied status ---------- */
function renderAudit() {
  const a = Z.data?.audit || [];
  $("#zed-audit").innerHTML = `<h3>Recent changes</h3><div class="alog">${a.slice(0, 12).map((x) => `<div><span class="at">${fmtHM(x.at)}</span>
    <span>${esc(x.action)} ${esc(x.entity)} <b>${esc(x.after?.name || x.entity_id)}</b> · ${esc(x.actor)}</span></div>`).join("") || `<span class="note">No changes yet.</span>`}</div>
    <p class="note">Every change is kept in Greenplum (ag_silver.zone_audit) and cannot be edited.</p>`;
}

function renderStatus() {
  if (!Z.data) return;
  const v = Z.data.version, a = Z.data.applied || {}, ok = S.cameras.filter((c) => a[c.cam] === v).length;
  $("#zed-status").innerHTML = ok === S.cameras.length
    ? `<span class="ok">✓ Live on all ${ok} cameras</span>`
    : `<span class="wait">Applying… ${ok}/${S.cameras.length} cameras running the latest zones</span>`;
}

function watchApplied() {
  clearInterval(Z.poll);
  let n = 0;
  Z.poll = setInterval(async () => {
    n++;
    const r = await fetch("/api/zones").then((x) => x.json()).catch(() => null);
    if (r) { Z.data.applied = r.applied; Z.data.version = r.version; renderStatus(); renderCams(); }
    const done = r && S.cameras.every((c) => r.applied[c.cam] === r.version);
    if (done || n > 20) { clearInterval(Z.poll); if (done && Z.msg && !Z.msg.startsWith("!")) { Z.msg = Z.msg.replace("Sending to the camera…", "Live on the camera."); renderForm(); } }
  }, 700);
}
