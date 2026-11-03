// Stack view: the target architecture as a project manager would draw it, with live numbers on each box.
// Hub and spoke: each site (one GPU box, VKS on VCF Edge) runs cameras to alarms on its own; the data centre (Tanzu
// Platform on VCF) gathers, assesses and manages; Argo CD rolls each release out to the sites' VKS. Drawn as the target deployment (no Live/Planned badges), on
// a fixed 1360x900 canvas that is scaled to the window; arrows are SVG, boxes are HTML.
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
  ["vcf", 170, 140, 690, 700, "Each site", "VKS on VCF Edge"],
  ["app", 185, 372, 500, 196, "ag-vision", "one worker per camera"],
  ["paif", 185, 600, 500, 200, "Site GPU", "NVIDIA · Triton"],
  ["vcf", 940, 140, 405, 700, "Data centre", "the hub · Tanzu Platform on VCF"],
  ["paif", 948, 648, 194, 180, "Private AI Foundation", ""],
];
// Boxes: id -> [x, y, w, kind, icon, title, subtitle, tech]. kind: hot = on the alert path, ai = inference.
const NODES = {
  op: [330, 12, 200, "hot", "user", "Security officer", "Makes every decision", "At the site"],
  cam: [15, 430, 140, "hot", "cam", "Cameras", "Perimeter video", "Any RTSP camera"],
  pre: [200, 430, 150, "hot", "pre", "Motion Detector", "Skips still frames", "CPU · no model"],
  eye: [365, 430, 150, "hot", "eye", "Motion Analyzer", "Finds people", "RF-DETR"],
  zone: [530, 430, 150, "hot", "zone", "Follow & Check Zones", "Tracks people in zones", "Areas · tripwires"],
  bell: [330, 222, 200, "hot", "bell", "Site console", "Alarms, wall, zones", "Works with the link down"],
  bus: [705, 430, 140, "hot", "bus", "Site RabbitMQ", "Events, kept 7 days", "Never video"],
  det: [365, 664, 150, "ai", "chip", "Vision models", "RF-DETR · OSNet-AIN", "On the site GPU"],
  up: [705, 664, 140, "", "flow", "Uplink", "Store and forward", "Alarms first"],
  hop: [1100, 12, 220, "", "user", "Operations centre", "Every site on one page", "At the data centre"],
  hub: [1150, 190, 180, "", "bell", "Operations centre app", "Fleet · alarms · metrics", "Release rings · caps"],
  gem: [955, 190, 180, "", "bolt", "GemFire", "Live view of every site", "In-memory"],
  hrmq: [955, 400, 180, "", "bus", "Tanzu RabbitMQ", "Every site's events", "Kept 14 days"],
  tri: [955, 530, 180, "ai", "tri", "Triage agent", "Routine · Review · Urgent", "Code rule · model words"],
  llm: [962, 700, 166, "ai", "chat", "Language model", "Triage, briefing, Ask", "Gemma 4 26B · Google"],
  scdf: [1150, 400, 180, "", "flow", "Data Flow", "Events into the warehouse", "Spring Cloud Data Flow"],
  db: [1150, 530, 180, "", "db", "Greenplum", "The record of every site", "Analysis in-database"],
  lake: [1150, 700, 180, "", "lake", "Tanzu Data Lake", "Clips of alarms", "Written through PXF"],
};
// Arrows: [wire id, kind, both ways, points, label lines, label x, y, anchor]
const EDGES = [
  ["op", "alert", true, [[430, 116], [430, 222]], ["Alerts · snapshots", "Acknowledge · clear"], 440, 160, "start"],
  ["pre", "alert", false, [[155, 482], [200, 482]], [], 0, 0, ""],
  ["eye", "alert", false, [[350, 482], [365, 482]], [], 0, 0, ""],
  ["zone", "alert", false, [[515, 482], [530, 482]], [], 0, 0, ""],
  ["bus", "alert", false, [[680, 482], [705, 482]], [], 0, 0, ""],
  ["bell", "alert", true, [[775, 430], [775, 300], [530, 300]], ["Alarms · zone settings"], 650, 292, "middle"],
  ["det", "infer", true, [[440, 534], [440, 664]], ["Frames → people"], 449, 602, "start"],
  ["up", "flow", false, [[775, 534], [775, 664]], ["Every event"], 784, 602, "start"],
  ["wan", "flow", true, [[845, 716], [905, 716], [905, 452], [955, 452]], ["Events, alarms first →", "← Fleet settings, releases"], 775, 792, "middle"],
  ["tri", "infer", true, [[530, 248], [890, 248], [890, 582], [955, 582]], ["Triage · briefing · Ask · Activity"], 710, 240, "middle"],
  ["trillm", "infer", true, [[1045, 634], [1045, 700]], [], 0, 0, ""],
  ["scdf", "flow", false, [[1135, 452], [1150, 452]], [], 0, 0, ""],
  ["db", "flow", false, [[1240, 504], [1240, 530]], [], 0, 0, ""],
  ["lake", "flow", false, [[1240, 634], [1240, 700]], [], 0, 0, ""],
  ["gem", "flow", false, [[1000, 400], [1000, 294]], ["Live state"], 1008, 352, "start"],
  ["fleet", "flow", false, [[1200, 294], [1200, 340], [1100, 340], [1100, 400]], ["Fleet settings"], 1150, 332, "middle"],
  ["hubgem", "flow", true, [[1135, 242], [1150, 242]], [], 0, 0, ""],
  ["hop", "flow", true, [[1210, 116], [1210, 190]], [], 0, 0, ""],
];

const METRIC = {
  cam: () => `${S.cameras.filter((c) => c.state === "live").length}/${S.cameras.length || "–"} live`,
  pre: () => prefilterMetric(),
  eye: () => `${inViewNow()} people in view`,
  zone: () => { const n = Object.keys(S.occupied).length; return `${n} camera${n === 1 ? "" : "s"} occupied`; },
  bell: () => `${S.alarms.filter((a) => a.state !== "CLEARED").length} open alarms`,
  bus: () => `${ST.rate ?? "—"} events / min`,
  up: () => !ST.hub ? "no hub: standalone" : ST.hub.link === "up" ? `linked${ST.hub.backlog ? ` · ${num(ST.hub.backlog)} waiting` : ""}`
    : `down · ${num(ST.hub.backlog)} waiting`,
  hrmq: () => ST.hub ? `${num(Object.values(ST.hub.sent || {}).reduce((a, b) => a + b, 0))} sent from this site` : "—",
  db: () => `${num(ST.rows?.zone_events)} events stored`,
  det: () => `${avgDet()} ms per frame`,
  llm: () => `${ST.agent?.questions ?? 0} questions answered`,
  tri: () => ST.triage?.on ? `${num(ST.rows?.triaged)} alarms triaged` : "off: no language model",
  lake: () => ST.clips?.on ? `${num(ST.rows?.clips)} alarm clips${ST.clips.failed ? ` · ${ST.clips.failed} not stored` : ""}` : "clips off",
};

const MODELS = [
  ["Find people in each frame", "Site", "RF-DETR Medium", "Roboflow · US", "Apache-2.0"],
  ["Follow a person across cameras", "Site", "OSNet-AIN", "QMUL · UK", "MIT code, research weights*"],
  ["Triage each alarm: check the crop, word the reasons", "Data centre", "Gemma 4 26B (vision)", "Google · US", "Gemma terms*"],
  ["Answer questions (Ask), write the shift briefing", "Data centre", "Gemma 4 26B", "Google · US", "Gemma terms*"],
  ["Describe clothing on an alarm", "Data centre", "Gemma 4 26B (vision)", "Google · US", "Gemma terms*"],
];

// What happens where (the panels under the diagram). Keep in step with CLAUDE.md "When a site's link is down".
const WHERE = [
  ["At each site", "One GPU box per facility, running VKS on VCF Edge. It needs nothing from the data centre to raise an alarm.", [
    "Cameras to an alarm in about a second: people found on the site GPU, followed, checked against zones.",
    "The security officer acknowledges and clears here: the alarm queue, the wall, following across cameras.",
    "Seven days of events on the site's own RabbitMQ. A restarted console rebuilds its open alarms from them.",
    "Fingerprints for following live in memory for one walking window and never leave the site.",
    "The uplink sends every event to the data centre as it happens, alarms first, and holds them while the link is down.",
    "Every part runs on the site's own Kubernetes (VKS), which restarts anything that stops, with or without the link.",
  ]],
  ["At the data centre", "Tanzu Platform on VCF: one place that gathers, assesses and manages every site.", [
    "The language model: triage of each alarm, the shift briefing, and Ask.",
    "The record: every event and decision in Greenplum, alarm clips in the data lake. Activity reads it.",
    "The operations centre: every site's link, cameras and open alarms; alarms and metrics across sites.",
    "Fleet management: Argo CD rolls each release out to the sites' VKS from Git, one ring at a time (canary, early, broad); bandwidth caps per site.",
    "GemFire keeps the live view of every site in memory; Data Flow streams events into the warehouse.",
  ]],
];
// Click a box: what it does, where it runs, what happens to it when the link drops. [title, where, what, link down]
const ABOUT = {
  op: ["Security officer", "Site", "Watches the wall and the alarm queue on the site console. Every decision is theirs: acknowledge, clear, agree or disagree with triage. Argus describes; it never decides.", "Works as before: alarms keep coming."],
  cam: ["Cameras", "Site", "Any RTSP camera, on the site's own network. Video stays at the site: it never goes over RabbitMQ and never crosses the WAN. Only the clip of an alarm that needs review is sent, as evidence.", "Unaffected."],
  pre: ["Motion Detector", "Site, CPU", "Compares each frame with a learned background in about 1 ms, and skips the GPU when nothing moved near a zone. It only saves GPU work: a frame still goes to the detector if anything moved in or near a zone, if someone is tracked, or every 2 s.", "Unaffected."],
  eye: ["Motion Analyzer", "Site, GPU", "Finds people in each frame with RF-DETR on the site GPU (Triton, TensorRT). Every frame is sent at one size, so the GPU never rebuilds its engine mid-alarm.", "Unaffected."],
  zone: ["Follow & Check Zones", "Site", "Follows each person frame to frame and checks their feet against the camera's zones: areas (alarm after a dwell), tripwires (alarm on an inward crossing) and exclusions. Zones carry schedules, so a zone can be armed after hours only.", "Unaffected. Editing zones needs the link (they are stored at the data centre); the site keeps the last ones it was given."],
  bell: ["Site console", "Site", "One alarm per camera while it is open; people who enter join it. The alarm card and the lit camera appear at once. It also follows a person between linked cameras (appearance plus walking time), keeps the alarm queue, and cuts each alarm's clip. If it restarts it rebuilds its open alarms from the site's own events.", "Alarms, acknowledge, clear and following carry on. Triage, the briefing, Ask and Activity say they need the link."],
  bus: ["Site RabbitMQ", "Site", "The site's event bus: zone events, alarm actions, tracks, handoffs and the zone settings, kept as streams for 7 days. Every part of the site reads from it, and nothing on it is lost when a reader restarts.", "Keeps everything until the link returns."],
  det: ["Vision models", "Site, GPU", "RF-DETR finds people (Roboflow, US, Apache-2.0). OSNet-AIN turns a few crops of a person into an appearance fingerprint for following between cameras (QMUL, UK). Fingerprints stay in memory for one walking window and never leave the site.", "Unaffected."],
  up: ["Uplink", "Site", "Store and forward. Reads the site's streams from where it last stopped and sends them to the data centre, alarms first, then handoffs, zone events and tracks. Each message counts as sent only when the data centre confirms it, so an outage or restart resumes exactly where it stopped. Sends a heartbeat every 5 s and reads the fleet settings back.", "Holds every event and counts the backlog. When the link returns it drains, alarms first: nothing lost or doubled."],
  hop: ["Operations centre", "Data centre", "The people who look after every site: which sites are linked, open alarms across sites, response times, and which release each site runs.", "Sees the site as down, then out of contact after 20 s without a heartbeat."],
  hub: ["Operations centre app", "Data centre", "One page for every site. Fleet: each site's link, cameras, open alarms, backlog and release. Alarms across sites with triage priority. Metrics: alarms per hour, time to acknowledge and clear, triage mix, link uptime. Management: release rings and bandwidth caps, with a change log. Setting a ring's release is a commit to Git: Argo CD rolls it out to that ring's sites, with rollback.", "Shows the site's last report and how long it has been silent. Argo CD finishes a rollout to the site when it returns."],
  gem: ["GemFire", "Data centre", "Keeps the live view of every site in memory (open alarms, link state), so the operations centre answers instantly without querying the warehouse.", "Holds the site's last known state."],
  hrmq: ["Tanzu RabbitMQ", "Data centre", "Receives every site's events on one stream, kept 14 days, each tagged with its site. Also carries the fleet settings back out: every site reads the latest from it, so nothing is pushed into a site.", "Receives the site's backlog when it reconnects."],
  tri: ["Triage agent", "Data centre", "An advisory priority on each alarm: Routine, Review or Urgent. The model looks at the crop (a person? moving how?), a fixed rule in code sets the priority, and the model words the reasons. It orders the security officer's queue but never hides, acknowledges or clears an alarm.", "Does not run. The alarm stays in Needs review, says why, and is triaged when the link returns."],
  llm: ["Language model", "Data centre", "Gemma 4 26B (Google, US), open-weight, on VMware Private AI Foundation with NVIDIA. It does triage's look and wording, writes the shift briefing from facts the code computes, and answers Ask with six fixed, read-only query tools. It is never on the alarm path.", "Unreachable from the site: the briefing keeps the last one and Ask says the link is down."],
  scdf: ["Data Flow", "Data centre", "Spring Cloud Data Flow streams every site's events into Greenplum, each row with its site, and keeps GemFire's live view current. A repeat delivery is dropped, not doubled.", "Waits for the site's backlog."],
  db: ["Greenplum", "Data centre", "The record of every site: zone events, tracks, alarms and every action on them, handoffs, triage runs and verdicts, zones and their change log, fleet settings. Activity, Ask, the briefing and the operations centre's metrics all read it. Analysis runs in the database.", "Has the site's events up to the moment the link dropped; the rest arrive when it returns."],
  lake: ["Tanzu Data Lake", "Data centre", "The clips of alarms that need review: the camera's own video, about 20 s around the alarm, cut without re-encoding. Written through Greenplum (PXF), so the console needs no Hadoop client. Routine alarms keep no clip.", "Clips wait at the site and upload when the link returns."],
};
// An alarm, step by step. [where, what]
const ALARM_STEPS = [
  ["Site", "The camera streams to the site box. The Motion Detector skips still frames."],
  ["Site GPU", "RF-DETR finds people; each is followed from frame to frame."],
  ["Site", "A person's feet enter an armed zone: a zone event goes on the site's RabbitMQ."],
  ["Site", "The console raises the alarm: the camera lights red and the card appears, about a second after the frame."],
  ["Site", "If the person came from a linked camera, the alarm says where they were possibly seen before."],
  ["Data centre", "About 8 s later the triage agent looks and sets a priority; Review and Urgent pop up for the officer."],
  ["Site", "The security officer acknowledges and clears. Every step is recorded with who did it."],
  ["Data centre", "The uplink has sent each step as it happened: Greenplum holds the record, the data lake the clip, the operations centre shows it across sites."],
];
// What stands in for the target today. Keep in step with CLAUDE.md "Dev deployment today".
const DEMO_TODAY = [
  ["The two sites", "One workstation stands in for both sites' GPU boxes, with one RTX GPU shared, and recorded MEVA footage (CC-BY-4.0, Kitware and IARPA) as the cameras. A script starts their processes; VKS is not used yet."],
  ["Releases", "Applied to the two sites by hand. The rings and the release each should run are live; Argo CD rolling them out to each site's VKS is the target."],
  ["Eight more sites", "Simulated, and marked so: they send heartbeats only, so no alarm or metric comes from them."],
  ["Data centre", "Tanzu Platform, with the operations centre, its ingest and the simulated sites running on it."],
  ["Data Flow", "A small ingest app on Tanzu Platform does its job until the Data Flow processors are built."],
  ["GemFire", "Created on the platform, not used yet: the operations centre reads Greenplum directly."],
  ["Language model", "Gemma 4 on a shared GPU host stands in for Private AI Foundation."],
];
const LINK_DOWN = [
  ["Detection, zones, alarms, acknowledge and clear, following", "Carry on at the site"],
  ["Alarm clips", "Cut at the site, held, uploaded when the link returns"],
  ["Triage", "Waits: the alarm stays in Needs review and says why"],
  ["Shift briefing, Ask, Activity, zone editing", "Say they need the link"],
  ["Events", "Kept at the site, sent alarms first when the link returns: nothing lost or doubled"],
  ["A part of the site that stops", "Restarted by the site's own VKS"],
  ["A new release", "Waits; the site keeps running the one it has, and Argo CD finishes the rollout when the link returns"],
];
// How a release reaches a site (target: Argo CD, GitOps). Keep in step with CLAUDE.md "Releases". [where, title, what]
const RELEASE_STEPS = [
  ["Data centre", "Build", "Each Argus app is a container image, built once. Its Kubernetes manifests live in Git beside the code."],
  ["Data centre", "Set a ring's release", "Set or Promote in the operations centre is a commit to Git: this ring's sites run this version."],
  ["Over the WAN", "Copy the images", "The images go to each site's own registry (Harbor) first, so the rollout itself needs nothing from the WAN."],
  ["Data centre", "Argo CD syncs", "Argo CD sees the commit and applies it to the VKS of each site in the ring."],
  ["Site", "Roll out", "The site's VKS starts the new version beside the old one and switches over when it passes its health check."],
  ["Site", "Report", "If the new version fails its check, the old one keeps running and Argo CD marks the site degraded; rolling back is a revert in Git. The heartbeat reports the release the site runs."],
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
    <div class="legend-k" style="top:868px"><span><i class="alert"></i>Alert path</span><span><i class="flow"></i>Supporting flow</span><span><i class="infer"></i>AI inference</span></div>
    <div class="onsite" style="left:580px;right:auto"><svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>Alarms never wait for the data centre<span>No cloud service, no internet at runtime</span></div>
    ${BOXES.map(box).join("")}
    <svg class="wires" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><defs>${["alert", "flow", "infer"].map(marker).join("")}</defs>
      <rect class="wan" x="868" y="140" width="64" height="700" rx="10"/><text class="wan-l" x="900" y="166" text-anchor="middle">WAN</text>
      <text x="900" y="184" text-anchor="middle">may drop</text>${EDGES.map(edge).join("")}</svg>
    ${Object.entries(NODES).map(nd).join("")}
  </div>`;
}

function buildStack() {
  $("#stack").innerHTML = `
    <div class="stk-head"><div><h1>How Argus works</h1>
      <p>Each site turns a camera frame into a security officer's alert in under a second, on its own. The data centre gathers, assesses and manages every site.</p></div>
      <button class="btn ghost reset" id="demo-reset" title="Before a demo: clear every open alarm here and restore a cut link. Nothing is deleted; the clears are recorded as a demo reset.">Reset demo</button></div>
    <div class="arch-wrap">${diagram()}</div>
    <div class="explain">
      <div class="panel about" id="about"></div>
      <div class="panel"><h3>An alarm, step by step</h3>
        <ol class="steps">${ALARM_STEPS.map(([w, t]) => `<li><span class="at ${w === "Data centre" ? "dc" : ""}">${w}</span>${t}</li>`).join("")}</ol>
        <p class="note">Steps 1 to 5 and 7 happen at the site and need nothing from the data centre.</p></div>
    </div>
    <div class="where">${WHERE.map(([h, lede, items]) => `<div class="panel"><h3>${h}</h3><p class="note">${lede}</p>
      <ul>${items.map((t) => `<li>${t}</li>`).join("")}</ul></div>`).join("")}
      <div class="panel"><h3>Between the site and the data centre</h3><p class="note">One link per site, which may be slow or drop for hours.</p>
        <ul><li><b>Up:</b> every event, as it happens, alarms first. The site counts a message sent only when the data centre confirms it, so an outage or a restart resumes exactly where it stopped.</li>
          <li><b>Down:</b> the fleet settings (each site's release ring and a bandwidth cap), which sites pull; and new releases: Argo CD copies the images to the site's own registry (Harbor), then rolls them out on its VKS, one ring at a time.</li>
          <li><b>While linked:</b> the site console asks the data centre for triage, the briefing, Ask and Activity, and uploads alarm clips.</li>
          <li><b>Every 5 s:</b> a heartbeat with the site's cameras, backlog and release. The operations centre calls a site out of contact after 20 s without one.</li></ul></div>
      <div class="panel"><h3>When a site's link drops <span class="legend" id="link-now"></span></h3>
        <table class="tbl">${LINK_DOWN.map(([k, v]) => `<tr><td><b>${k}</b></td><td>${v}</td></tr>`).join("")}</table>
        <p class="note">Measured on this demo: a 60 s outage with alarms raised during it; every event reached the record exactly once.</p></div></div>
    <div class="panel rel-how"><h3>How a release reaches a site <span class="legend">Argo CD (GitOps), one ring at a time</span></h3>
      <ol class="rel-flow">${RELEASE_STEPS.map(([w, k, t]) => `<li><span class="rel-at ${w === "Site" ? "" : w === "Data centre" ? "dc" : "wan"}">${w}</span>
        <b>${k}</b><p>${t}</p></li>`).join("")}</ol>
      <div class="rel-foot">
        <div><b>Rings.</b> Canary first, a site or two. When they report the new release healthy, <i>Promote</i> moves it to early, then broad. A bad release stops at canary.</div>
        <div><b>Link down.</b> Nothing changes at that site: it keeps the release it has. Argo CD finishes the rollout when the link returns, from images already copied.</div></div>
      <p class="note">Argo CD needs Kubernetes: it runs on a VKS cluster at the data centre and deploys only to Kubernetes, which is why every app at a site is a container on the site's VKS.</p></div>
    <div class="panel tri-how"><h3>How an alarm is triaged <span class="legend">advisory, off the alarm path: the alarm is already on screen</span></h3>
      <div class="tri-steps">${TRIAGE_STEPS.map(([k, t], i) => `<div><b><i>${i + 1}</i>${k}</b><p>${t}</p></div>`).join("")}</div>
      <table class="tbl tri-rules">${TRIAGE_RULES.map(([p, r]) => `<tr><td>${triChip({ priority: p })}</td><td>${r}</td></tr>`).join("")}</table>
      <div class="tri-foot"><span id="tri-measure"></span><button class="btn ghost" id="tri-log">See every decision and its reasons</button></div>
      <p class="note">Up front in the Alarms pane: Urgent, then Review, then alarms not yet triaged; Routine folds below. The officer can agree or disagree with each one, and every look is in the audit trail.</p></div>
    <div class="stk-grid">
      <div class="panel"><h3>AI models</h3>
        <table class="tbl"><tr><th>Job</th><th>Runs at</th><th>Model</th><th>Made by</th><th>Licence</th></tr>
        ${MODELS.map((m) => `<tr><td>${m[0]}</td><td>${m[1]}</td><td><b>${m[2]}</b></td><td>${m[3]}</td><td>${m[4]}</td></tr>`).join("")}
        </table>
        <p class="note">US-made models first, UK/EU second, never PRC-origin. Open-weight models only, held on the customer's hardware with checksums. *Gemma's licence and the OSNet-AIN weights (trained on a research-only dataset) are flagged for legal review.</p></div>
      <div class="stk-side">
        <div class="panel"><h3>Guardrails</h3>
          <ul class="never"><li>Never recognises faces or identifies anyone</li><li>No watchlist or identity database</li>
            <li>No video, images or questions sent to a cloud service</li><li>AI describes; the security officer decides</li><li>Alarms never wait for the data centre or its language model</li>
            <li>Triage judges the situation, never the person, and never hides or clears an alarm</li></ul></div>
        <div class="panel"><h3>Live record <span class="legend">Greenplum, at the data centre</span></h3>
          <div class="rec" id="rec"></div></div>
      </div>
    </div>
    <details class="panel demo-today"><summary>In this demo: what stands in for the target today</summary>
      <table class="tbl">${DEMO_TODAY.map(([k, v]) => `<tr><td><b>${k}</b></td><td>${v}</td></tr>`).join("")}</table></details>`;
  showAbout(null);
  document.querySelectorAll(".arch .nd").forEach((el) => {
    el.tabIndex = 0;
    el.onclick = () => { showAbout(el.dataset.step); $("#about").scrollIntoView({ behavior: "smooth", block: "nearest" }); };
    el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); showAbout(el.dataset.step); } };
  });
  $("#demo-reset").onclick = demoReset;
  $("#tri-log").onclick = () => { openCam(null, 60); setTimeout(() => document.querySelector(".trilog")?.scrollIntoView({ behavior: "smooth" }), 900); };
  window.addEventListener("resize", fitStack);
}

function showAbout(id) {
  document.querySelectorAll(".arch .nd.sel").forEach((el) => el.classList.remove("sel"));
  const a = ABOUT[id];
  if (!a) {
    $("#about").innerHTML = `<h3>What each box does</h3><p class="about-hint">Select any box in the diagram to see what it does,
      where it runs, and what happens to it when a site's link drops.</p>
      <p class="note">Gold boxes are the alarm path, all at the site. Blue boxes are AI models. The rest supports, records and manages.</p>`;
    return;
  }
  document.querySelector(`.arch .nd[data-step="${id}"]`)?.classList.add("sel");
  const [title, where, what, down] = a;
  $("#about").innerHTML = `<h3>${title} <span class="legend">${where}</span></h3><p>${what}</p>
    <p class="about-down"><b>When the link drops:</b> ${down}</p>
    <button class="btn ghost" id="about-x">Back to the overview</button>`;
  $("#about-x").onclick = () => showAbout(null);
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
    ST.rows = d.rows; ST.agent = d.agent; ST.follow = d.follow; ST.triage = d.triage; ST.clips = d.clips; ST.hub = d.hub;
    if (ST.lastTriage != null && d.triage?.runs > ST.lastTriage) pulse(["bell", "tri", "llm"]);
    ST.lastTriage = d.triage?.runs ?? null;
    const now = Date.now();
    ST.hist.push([now, d.events_seen]); ST.hist = ST.hist.filter(([t]) => now - t <= 60000);
    if (ST.hist.length > 1) {
      const [t0, e0] = ST.hist[0];
      ST.rate = Math.round(((d.events_seen - e0) * 60000) / Math.max(1, now - t0));
    }
    if (ST.lastEvents != null && d.events_seen > ST.lastEvents) pulse(["zone", "bus", "up", "wan", "hrmq", "scdf", "db"]);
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

// Two steps, no browser dialog: the first click says what will happen, the second does it.
let resetArmed = null;
async function demoReset() {
  const b = $("#demo-reset");
  const open = S.alarms.filter((a) => a.state !== "CLEARED").length;
  if (!resetArmed) {
    b.textContent = `Clear ${open} open alarm${open === 1 ? "" : "s"}${S.hub?.simulated_outage ? " and restore the link" : ""}?`;
    b.classList.add("armed");
    resetArmed = setTimeout(() => { resetArmed = null; b.textContent = "Reset demo"; b.classList.remove("armed"); }, 5000);
    return;
  }
  clearTimeout(resetArmed); resetArmed = null;
  b.disabled = true;
  try {
    const r = await fetch("/api/demo/reset", { method: "POST" });
    const out = r.ok ? await r.json() : null;
    b.textContent = out ? `Done: ${out.cleared.length} cleared${out.link_restored ? ", link restored" : ""}` : "Reset failed";
  } finally {
    b.classList.remove("armed");
    setTimeout(() => { b.disabled = false; b.textContent = "Reset demo"; }, 3000);
  }
}

function renderStackLive() {
  if ($("#stack").hidden) return;
  for (const [k, f] of Object.entries(METRIC)) {
    const b = document.querySelector(`[data-m="${k}"]`); if (b) b.textContent = f();
  }
  const alarm = Object.keys(S.occupied).length > 0;
  for (const k of ["zone", "bell", "op"]) document.querySelector(`.nd[data-step="${k}"]`)?.classList.toggle("alarm", alarm);
  document.querySelector('.nd[data-step="eye"]')?.classList.toggle("busy", inViewNow() > 0);
  const cut = !!ST.hub && ST.hub.link !== "up";  // the hub-held paths wait; everything at the site carries on
  document.querySelector('.nd[data-step="up"]')?.classList.toggle("cut", cut);
  for (const w of ["wan", "tri"]) document.querySelector(`[data-wire="${w}"]`)?.classList.toggle("cut", cut);
  $("#link-now").textContent = !ST.hub ? "" : cut ? "this site's link is down now" : "this site is linked now";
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
