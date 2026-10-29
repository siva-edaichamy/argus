# Argus — agent operating contract
## Perimeter person detection | Air-gapped, open-weight vision demo (federal)

This is the operating contract for coding agents (Claude Code, Codex) in this repo. `PLAN.md` is the design record, and `HANDOFF.md` is the original planning brief. Measured results live in `eval/`.

`CLAUDE.md` and `AGENTS.md` are **byte-identical**: Claude Code reads the first, Codex the second. A pre-commit hook refuses a commit where they differ: `scripts/check_agent_doc_sync.sh`, installed with `sh scripts/install_hooks.sh` once per clone. Edit one, then `cp CLAUDE.md AGENTS.md`.

**Division of labour.** Claude Code writes the code; Codex reviews and tests it. Review findings go back as issues or notes, not as silent rewrites. Codex may add files of its own, so stage only the files you changed. Never use `git add -A`.

**Names.** The product is **Argus**. Identifiers use `argus`, and `ag` as the short prefix:
- the repo folder and the CF space `argus`;
- the `ag_bronze` / `ag_silver` / `ag_gold` schemas, the `ag.*` exchange and streams, the `ag-*` apps, the `ag_vision` / `ag_console` packages;
- the `AG_*` variables and `%LOCALAPPDATA%\argus`.

Two exceptions keep their original names, because renaming them needs a Greenplum superuser and a `pg_hba.conf` change: the **database `terriwatch`** and the **roles `tw_owner` / `tw_app`**.

The person at the console is a **security officer** in all text people read. Stored identifiers such as `operator@console` stay as they are.

## What Argus is

Argus watches perimeter cameras and raises an alarm **only when a person is in a protected zone**. It describes the person and can follow them across cameras. **It never identifies anyone.** Everything runs on site on open-weight models, with no internet at runtime.

It is a Broadcom/Tanzu demo for a US Federal agency to highlight the art of the possible with AI solutions from Broadcom.

### Demo story

1. **Quiet perimeter.** Seven live cameras, zones drawn. Movement outside zones (wind, cars, people on the road) raises nothing.
2. **Intrusion.** A person enters a zone. Within about a second the camera lights red and an alarm card appears with a crop, the zone and the time.
3. **Night.** The thermal camera (cam5) works the same way. Colour is never guessed in IR.
4. **Handoff.** Someone leaves the bus lot (cam6) and arrives at the station entrance (cam7). The alarm shows "possibly seen next on Bus station entrance" with the other camera's crop, and an alarm the person raises there joins the same incident.
5. **The security officer acts.** Acknowledge, then clear. Every step lands in the audit trail.
6. **Ask.** The shift briefing already sits beside the alarms. Type in the header bar: "What happened at the loading dock in the last hour?" The answer comes from the recorded events.
7. **How it works.** The architecture on one page, with live numbers.

## Non-negotiables

- **No identification.** No face recognition, no stored face crops, no watchlist, no identity store. Cross-camera linking uses appearance fingerprints plus camera layout and walking time.
  - Fingerprints travel only on the transient `ag.reid` queue and live only in the follower's memory. They never go on a stream or into Greenplum.
  - They are dropped when the walking window passes, or at once when the alarm is cleared.
  - A link is a *possible* match, and the UI words it that way.
  - **Alarm clips** (user decision 2026-10-26) are the camera's own video of an alarm that needs review, kept as evidence in the data lake. They are never processed for identity, never kept for Routine alarms, and never in git.
- **No network at runtime.** No CDN, Google Fonts, telemetry or model download on first run. Vendor everything and checksum the weights. No cloud AI service is ever in the path.
- **Licences.** Apache-2.0, MIT or BSD only.
  - **No AGPL**, so no `ultralytics` YOLO, and no GPL in shipped code.
  - Gemma's licence, NVIDIA's EULA, LGPL FFmpeg, OFL fonts and research-only re-ID weights are **flagged for legal review in `docs/provenance.md`, never hidden**.
  - Every new dependency gets a provenance entry *before* it is added.
- **Model origin.** US first; UK or EU second (OSNet, Mistral). **Never PRC-origin**: no Qwen, InternVL, YOLOX/Megvii, TransReID or SOLIDER. This applies even where the shared Ollama host offers such a model.
- **Platform preference.** When there's a choice, use RabbitMQ, SCDF, Tanzu Platform, Tanzu Data Lake, Greenplum and GemFire. **Video never goes over RabbitMQ**; only events do.
- **Nothing invented.**
  - No made-up accuracy, false-alarm, latency, customer or accreditation figure. Anything unmeasured is written `MEASURE`.
  - Results quote the run that produced them (`eval/`).
  - The Stack view shows the *target* deployment. Be ready to say what runs as a dev stand-in today (see Architecture).
- **Hedged outputs.** The language model says what it can't see. In IR, colour is `unknown`. Don't remove a hedge to make a card read better.
- **Alarm before description.** Nothing on the alarm path waits for a language model. A VLM description runs once per track, never per frame.
- **Secrets stay out of git.** Configuration comes from `vision/cameras.yaml` and a gitignored `.env`; ship `.env.example` only.
  - A camera URL with a password goes in `.env`, referenced as `rtsp: env:CAMn_RTSP_URL`.
  - Never hardcode a host, credential or camera URL.
  - FFmpeg repeats URLs in its errors, so mask them (`sources.safe`).
- **Data.** Build and test on **MEVA** (CC-BY-4.0; attribute Kitware and IARPA). Never commit footage, weights, crops or clips; they live in `%LOCALAPPDATA%\argus\`.
- **Shared infrastructure.** Never `DROP` an object Argus didn't create. Creating spaces or services on the shared foundation needs the user's OK. Accepting a licence or EULA needs the user's OK.

## Architecture

### Target (what the Stack view shows)

```
Cameras (RTSP) ─▶ Tanzu Platform ─────────────────────────────────────────── all on VMware Cloud Foundation
                   Argus vision app, one instance per camera:
                     Motion Detector (CPU prefilter) ─▶ Motion Analyzer (person detection) ─▶ Follow & Check Zones
                   Argus Console (separate app): wall, alarms, dashboard, zones, Ask, Stack
                       │ events                                   ▲ alarms, zone settings
                       ▼                                          │
                   Tanzu RabbitMQ (streams) ──▶ Tanzu Data Intelligence:
                                                  Data Flow (SCDF) ─▶ Greenplum (record + analysis) ─▶ Tanzu Data Lake
                                                  GemFire (open alarms, live tracks, re-ID gallery)
                   VCF Private AI Foundation with NVIDIA: Triton (RF-DETR, OSNet-AIN), language model (Gemma 4)
```

### Dev deployment today

| Piece | Runs on | Status |
|---|---|---|
| ag-vision, ag-console, devsink | Tanzu Platform, space `argus` (since 2026-10-29): `ag-cams` (the MEVA loops as RTSP cameras), `ag-vision` (one instance per camera), `ag-console`, `ag-devsink`; console at `https://argus.apps.tpcf.vmwaretag.net`. The workstation (`uvicorn`) still works for development; never run both at once, or every event arrives twice | live |
| Triton (RF-DETR) | WSL Ubuntu + Docker on the workstation's RTX 5070 Ti | target: Private AI Foundation / A100 |
| RabbitMQ 4.2.11 | the foundation (`p.rabbitmq`, `ag-rabbit`): bound on CF, reached by IP from the workstation | live |
| Greenplum 7.7, database `terriwatch` | external; on CF the user-provided service `ag-greenplum` (`deploy/cf/create_ups.py`, as `tw_app`) | live |
| SCDF `jdbc-sink` | — | `ag_console.devsink` stands in. It reads the same streams and writes the same tables |
| Ask model (Gemma 4 26B) | CF: the GenAI `ai-models` binding `ag-vlm`; the workstation: Ollama host (`AG_LLM_BASE_URL`) | live |
| Tanzu Data Lake (HDFS) | the Hadoop cluster `fusion_int` uses, reached only by Greenplum through the PXF server `hdfs` (HDFS user `fusion`) | alarm clips live. **Dev writes to `/tmp/argus-clips`** (`AG_CLIP_ROOT` in `.env`) until an HDFS admin creates `/argus-lake/clips` owned by `fusion`; then drop that line and rerun `db/apply.py` |
| GemFire | — | not built: waits on the tile. Alarms and the fingerprint gallery live in the console's memory, the record in Greenplum |
| Foundation API and apps (`*.sys` / `*.apps` DNS) | — | reachable from the workstation since 2026-10-29 (org `demos`). **The foundation has no internet**: apps install from vendored wheels |

## Components

| Path | What it is |
|---|---|
| `vision/ag_vision/` | **ag-vision**: one worker thread per camera (on CF, one instance per camera via `CF_INSTANCE_INDEX`). HTTP on 8090: `/health`, `/cams`, `/cams/{cam}/snapshot.jpg`, `/cams/{cam}/crops/{track_id}.jpg`, `/cams/{cam}/clip.mp4`, `/cams/{cam}/mjpeg` |
| `vision/cameras.yaml` | Cameras, their sources and default zones |
| `console/ag_console/` | **ag-console**: FastAPI on 8095. SSE `/api/stream`, alarms, `/api/dash/*`, `/api/ask`, `/api/zones` and `/api/policies`, `/api/stack`. `devsink.py` is the SCDF stand-in |
| `console/ui/` | Vanilla JS, no build step. `app.js` (wall and alarms), `dash.js` (dashboard and Ask), `zones.js` (editor), `stack.js` (architecture). Fonts vendored |
| `db/schema/*.sql` | Greenplum DDL, applied by `db/apply.py` as `tw_owner`. Every file is idempotent. `db/bootstrap.py` creates the database, roles and schemas on a new cluster (superuser, once; never DROPs) |
| `inference/` | Triton model configs (`rfdetr`, `osnet_ain`) and export tools. Weights live in `%LOCALAPPDATA%\argus\models` |
| `deploy/local/` | Triton in WSL, MediaMTX RTSP test, `rtsp_publish.py` (loops a file into RTSP) |
| `deploy/cf/` | `manifest.yml` (four apps), `ag_cams/` (MediaMTX plus `rtsp_publish.py`: the loops as RTSP cameras), `push.py` (builds each bundle in `%LOCALAPPDATA%\argus\cf` and pushes it), `create_ups.py` (`ag-greenplum` from `.env`), `rabbit_policy.py` (stream size caps), service creation and the space rename (run only with the user's OK) |
| `eval/` | MEVA fetch, load tests, prefilter check, re-ID research and bake-off |
| `docs/provenance.md` | Every model, dataset and dependency, with origin and licence |
| `stream/` | *Not yet created.* The SCDF Java processors and the `argus.stream` definition go here |

## Cameras

| ID | Name | MEVA camera | Picture | Purpose |
|---|---|---|---|---|
| cam1 | Campus lawn edge | G336 | 704×480 | busy lawn and roads |
| cam2 | North walkways | G436 | 704×480 | walkways plus a fence-line tripwire |
| cam3 | Building rear – loading | G301 | 704×480 | after-hours policy |
| cam4 | East side path | G300 | 704×480 | with an exclusion zone ("Bare tree") |
| cam5 | Bus lot (thermal) | G476 | 704×480 | night / IR story |
| cam6 | Bus lot | G341 | 1280×720 | handoff pair, side A |
| cam7 | Bus station entrance | G506 | 1280×720 | handoff pair, side B |
| cam8 | *(slot)* | — | — | the real RTSP camera. Commented out in `cameras.yaml`; URL in `CAM8_RTSP_URL` |

- The loops are MEVA 2018-03-07 17:00–17:10, built by `eval/fetch_meva.py` into `%LOCALAPPDATA%\argus\footage\loops`.
- cam6 and cam7 are a `sync` group, cut to the same seconds (17:00:05–17:10:00), so a person crossing between them arrives on time.
- Their views meet at the parked cars. In MEVID they share the most people of any camera pair (`eval/reid_research.md`).
- The demo camera is an EVERSECU 2K Wi-Fi PTZ. Park it on one preset, because zones are in picture coordinates. Use its sub-stream if it has one.

## Pipeline

**Frame source** (`sources.py`). One `frames()` generator per camera, for files or RTSP.
- Files are paced to real time and loop.
- RTSP reconnects with backoff up to 10 s. FFmpeg's `timeout` option is in µs.
- Frames wider than `AG_MAX_WIDTH` (1024; per camera `max_width`) are scaled during RGB conversion, at `AG_FPS` (10 in dev; plan on 5 for sizing).

**CPU motion prefilter** (`prefilter.py`). Off by default; turn on with `AG_PREFILTER=on`, or per camera with `prefilter: on|off`.
- It compares a 160 px green-channel frame with a learned background, about 1 ms per frame.
- It only removes GPU work, never an alarm decision. A frame still goes to the detector if anything moved in or near a zone (`AG_PREFILTER_MARGIN` 0.15), if someone is being tracked, or every 2 s regardless.
- Exclusion zones are ignored.

**Detection** (`detect.py`). RF-DETR Medium on Triton over gRPC; keep class 1 (person) at score ≥ `AG_DET_THRESHOLD` 0.35.
- **Every frame is resized to 576×576 before sending** (`AG_DET_SIZE`): the model's own size, one shape, about 1 MB per call.
- **Each camera has its own channel with `grpc.use_local_subchannel_pool`**, so a stalled connection is never shared or reused.
- Each call is `async_infer` with our own 10 s deadline. On a stall the channel is rebuilt, and the old one is closed in a background thread (`close()` can hang).
- At startup, `warmup()` makes several parallel calls with a long deadline, so TensorRT builds its engines before the cameras start.

**Tracking** (`track.py`). Our own IoU tracker with constant-velocity prediction (OC-SORT-style).
- A track is confirmed after 3 hits and ends after 15 misses.
- IDs are `<cam>-<run>-<seq>`.
- The tallest view is kept as the best crop.

**Following across cameras** (`reid.py` in ag-vision, `follow.py` in the console). Only cameras named in `cameras.yaml` `links` take part (cam6 ↔ cam7, walking window −10 s to +60 s; negative means the views overlap).
- While a person is tracked, the worker keeps up to 8 tight crops from the camera's own picture. Crops are taken at least 0.4 s apart, from people at least `AG_REID_MIN_H` (48) px tall, and not while another person covers the crop. Whole bodies are preferred.
- A fingerprint goes out **early** (3 crops, so an arrival can be linked while still in view) and **final** (track end). OSNet-AIN on Triton embeds the crops: 8 crops of 256×128 uint8, padded, one shape. The mean of the unit vectors is published on `reid.<cam>`, one background thread for all cameras.
- The console's follower compares an arrival only with people who left a linked camera inside the window. It links the best candidate when similarity ≥ `AG_REID_THRESHOLD` (0.65) and beats the runner-up by `AG_REID_MARGIN` (0.10). Each person links at most once each way.
- A link adds a trail step to the alarm the person was in, and to the arrival's alarm (now or when they enter a zone later), which then takes the same `incident_id`. It is recorded on `ag.handoffs`, without fingerprint or crop.
- `AG_REID=off` turns fingerprints off. Alarms never wait on following.

**Zones** (`zones.py`). Coordinates are normalised [0,1]; the test point is the person's feet (bottom-centre).
- **area**: alarm after `dwell_s` inside.
- **tripwire**: two points with a direction; alarm on an inward crossing that cuts the segment.
- **exclusion**: detections inside are dropped before tracking.

Zones use shared **policies**:
- schedule: always, or a time window that may cross midnight, in `AG_SITE_TZ` (America/New_York);
- `dwell_s`, `min_height_px` and `min_score`.

The zone editor is the source of truth:
- zones and policies live in Greenplum (`ag_silver.zone`, `zone_policy`, append-only `zone_audit`);
- the console publishes the whole config on `ag.config`, and ag-vision applies it live;
- a camera with no stored zones is seeded from `cameras.yaml`.

**Events** go to the topic exchange `ag.events`:

| Stream queue (`x-queue-type: stream`, 7-day max age) | Routing key | Content |
|---|---|---|
| `ag.zone-events` | `zone.<cam>` | enter / exit, with zone, policy and box. An enter says `crop: true`; the image stays in ag-vision (claim check, below) |
| `ag.tracks` | `track.<cam>` | a summary per track when it ends |
| `ag.alarm-events` | `alarm.#` | raised / updated / acknowledged / cleared |
| `ag.config` | `config.#` | the zone config. ag-vision reads from offset `last` |
| `ag.handoffs` | `handoff.<cam>` | one record per cross-camera link (no fingerprint, no crop), from the console |

**Crops never ride a stream** (claim check, 2026-10-29): ag-vision keeps each enter's crop in memory for 10 minutes (`CROP_KEEP_S`, at most 300 per camera) at `/cams/{cam}/crops/{track_id}.jpg`. The console fetches it on its own thread when an alarm takes that person's view, and holds it with the alarm. Nothing stores it. Only the transient `ag.reid` queue still carries a crop.

`ag.camera-health` is a classic queue with a TTL. `ag.reid` (`reid.<cam>`) is a classic, non-durable queue with transient messages, a 2-minute TTL and a 2,000-message cap. It carries the fingerprints, and the console consumes them as they arrive.

**Alarms** (`alarms.py`). One open alarm per camera; people who enter while it is open join it. States: NEW → ACKNOWLEDGED → CLEARED. Each change is published and recorded with the actor; a handoff is recorded as `followed`. An alarm carries an `incident_id` (its own id unless a handoff linked it) and a trail of handoff steps, with the other camera's crop until the alarm is cleared.

**Triage** (`triage.py`, user decision 2026-10-26). An advisory priority, **Routine / Review / Urgent**, on each alarm. It is never a "threat" verdict and judges the situation, never the person.
- Off the alarm path, one alarm at a time. It runs 8 s after the alarm is raised, 2 s after a handoff touches it, and once more 45 s later if someone is still inside; at most 3 runs.
- Each run has three steps:
  1. **Look:** Gemma 4 vision gets the crop and the current frame and says whether it is a person and what they are doing (movement only).
  2. **Decide:** the code computes the facts and the priority with `rubric()`.
     - Urgent: still inside an after-hours zone or past a tripwire after 30 s, or possibly followed into an after-hours zone.
     - Review: tripwire, after-hours zone, or a stay of 30 s or more.
     - Routine: otherwise, or the vision check sees no person.
  3. **Explain:** the model writes 2-3 reasons and a "look for", from the rubric's facts only. The code drops any reason with a number not in the facts, or a field name.
- **The model never picks the priority.** In testing it under-rated an after-hours stay, and over-rated a busy 24/7 forecourt by reading foot traffic as repeat visits. Zone-entry counts and the alarm's open time are kept from it for the same reason.
- Inputs and outputs exclude face, age, gender, ethnicity, clothing and carried objects.
- **It orders the queue** (user decision 2026-10-26). The Alarms pane has three folding groups: *Needs review* (Urgent, then Review, then not yet triaged), *Routine* and *Cleared*. An alarm not yet triaged, or whose triage failed, stays in Needs review: triage lowers an alarm only once it has looked. A Routine alarm raised on a later look moves back up with a pop-up. The header counts and the open-alarm pill count Needs review, Routine apart.
- **Focus** (user, 2026-10-26): when Needs review has alarms it opens and Routine folds; when it empties it folds and Routine opens (with nothing open at all, Needs review stays open to say so). This is applied when that changes or when a new alarm needs review, so the officer can still open either by hand in between.
- **No pop-up for Routine** (user, 2026-10-26). The alarm never waits: its card and the lit camera show at once. Only the new-alarm pop-up and chime wait for triage's first look (about 10 s), and show as soon as it says Review or Urgent, on a triage error, or after 20 s regardless. A Routine alarm gets none. With triage off (`/api/config` `triage: false`) the pop-up shows at once.
- The shift briefing gets the same split (`alarms_needing_review_now`, `routine_alarms_open_now`) and never calls a Routine alarm one that needs attention.
- Triage never acknowledges, clears or hides an alarm; Routine alarms still need acknowledging and clearing.
- **Every decision is reviewable** (user request 2026-10-26): Activity → *Triage decisions* lists one row per alarm, cleared ones included, read from `ag_gold.triage_run` (its latest look, the path of earlier priorities, the rule, the reasons, the look-for, the vision check and the officer's verdict), per site or per camera. How it works explains the three steps and the rules; `TRIAGE_RULES` in `stack.js` mirrors `rubric()`, so change both together.
- The security officer can **Agree / Disagree**. Runs and verdicts are alarm actions (`triaged`, `triage_verdict`) on `ag.alarm-events`, so they land in `alarm_audit` with the facts used. `ag_gold.triage_run`, `triage_verdict` and `triage_agreement` measure it. Triage precision is `MEASURE` until enough alarms are judged.

**Alarm clips** (`vision/ag_vision/clips.py`, `console/ag_console/clips.py`; user request 2026-10-26). Cameras stream constantly and nothing is recorded by default.
- ag-vision keeps the last `AG_CLIP_BUFFER_S` (60) seconds of each camera's **compressed packets, exactly as the camera sent them**, on one continuous wall-clock timeline (a looped file restarts at zero; a reconnect starts a new stream). A clip is a remux, never a re-encode: no GPL encoder, about 25-50 ms of CPU. It starts on the keyframe at or before the asked start, so it runs longer than asked by up to one keyframe interval (16 s in the MEVA loops; 1-2 s on most cameras).
- `GET /cams/{cam}/clip.mp4?start=&end=` (epoch seconds) cuts one; 410 when the start has left the buffer. Muxing copies the codec settings from a one-frame template made while the source was open: a stream built by hand from codec name and extradata muxes but does not decode.
- The console's keeper fetches each alarm's clip (`AG_CLIP_PRE_S` 5 before to `AG_CLIP_POST_S` 15 after it is raised) as soon as that window has passed, then keeps it only if the alarm needs review, as the Alarms pane splits them: Review, Urgent or a failed look store at once; Routine is held in memory in case a later look raises it, and dropped when cleared or after 10 min; unlooked alarms wait for triage, up to 5 min; triage off stores every alarm. At most 20 clips wait.
- Storing is one row into `ag_bronze.clip_out`, a PXF writable table (Parquet, the MP4 in `video`): Greenplum writes HDFS, so the console has no Hadoop client or route. Uploads run on their own thread and connection (300 s timeout), sent as base64 text. The alarm records `clip_stored` with the size, SHA-256 and window (alarm_audit), never the video. The alarm detail view plays it, read back through `ag_bronze.clip` (last 8 kept in memory).
- Off the alarm path entirely. Without PXF in the database the tables are skipped and the keeper stays off.

**Console views** (tabs Live · Activity · Zones · How it works; internally `console`, `dash`, `zones`, `stack`).
- **Live**, three panes:
  - middle: one large camera. When quiet it is the *patrol*: every 12 s the left column slides up one place and its top camera takes the centre, so every view gets a turn in case detection misses something (the user wants this). The mouse over any pane pauses it. With someone in a zone the centre splits: a *lane* below the large view holds the other cameras with someone in a zone, drifting slowly left to right. The camera whose right edge reaches the lane's end moves up into the large view for 30 s, then rejoins the lane on the left; it never drifts out of sight (an empty slot is kept at the right end). Sizes never change with how many cameras are busy (the user asked for this, 2026-10-26). A camera stays in the rotation until 8 s after its zone clears. An alarm never waits on an animation: the first busy camera goes straight to the large view;
  - left: the other cameras (*Up next*), still sliding during an alarm;
  - right: the alarm queue first (Routine folded below it, see Triage), then the shift briefing;
  - an *All cameras* button swaps the patrol for a grid of every camera; the alarm queue stays.
- **Activity**: site summary with drill-down per camera, each with the triage decisions log.
- **Zones**: the editor; a *schedule & sensitivity* (stored as a policy) can be applied to many cameras.
- **How it works** (the Stack view): box-and-arrow architecture with live numbers (the triage agent is its own box), how an alarm is triaged, the model table and Guardrails.
- **The new-alarm pop-up** is a compact card at the bottom of the right column, over the briefing: never over a camera (the user found the centred one blocked the large view, 2026-10-26). On narrow screens it is a banner at the top.

- **Status words** (from tester feedback, 2026-10-26). Each badge says one thing: *Zone occupied* (red) means someone is inside a zone now; *Open alarm* (amber) means an alarm is not yet cleared; *No signal* is camera health; recorded counts carry their window ("recorded in the last 1 h"). The header shows occupied-now and open alarms as two separate pills; the open-alarm pill shows only off Live (the Alarms pane says it there) and opens the queue. Say "Zone occupied" once, in the header pill: the centre pane is titled *Watching* (versus *Patrol*), a lit tile's banner gives only the zone and how many are inside, lane tiles have no banner, and alarm cards carry no occupied tag (their red "N inside now" line says it). Avoid "intrusion": the system observes a person in a zone. An alarm's `people` is zone entries since it was raised (a restarted track counts again), so label it that way, never as "people". Hidden badges carry no text and are `aria-hidden`.
- **Narrow screens** (≤ 860 px): one column and one page scroll, with no pane scrolling inside a pane. The order is alarms, then the selected feed, then the other cameras folded behind a toggle. The header wraps. Optional table columns hide (`.opt`) instead of scrolling sideways.

Keep engineering numbers (fps, detector ms, latency, confidence, pixel heights) off the security officer's surfaces: they live in How it works, Activity, and the folded *Technical* section of an alarm's detail view. The header has one system-status chip, shown only when something is wrong (a camera offline, detector or event bus down; details in its tooltip): when all is well the Live tab and the moving pictures say so. Each picture keeps its camera's own shape (`size` from ag-vision), letterboxed in the tile.

**Ask.** One read-only chat agent (`agent.py`):
- It runs Gemma 4 26B with tool calling, `reasoning_effort=none`, and a prompt that tells it to use its tools first.
- It has 6 fixed query tools (live status, summary, timeline, zone activity, alarms, possible handoffs) and never writes SQL, acts on alarms or identifies anyone.
- It is never on the alarm path.
- **The Ask bar sits in the header** on every view (`/` focuses it); the answer opens in the drawer. The floating button only shows on narrow screens.
- **Shift briefing** (`agent.Briefing`): a 3-bullet card in the console's right pane.
  - The code computes the facts: live alarms from the console, the last hour and possible handoffs from Greenplum.
  - The model only words them, with no tools. When it picked its own tools, it once named the wrong busiest camera.
  - It is written only while someone is viewing, at most every `AG_BRIEF_EVERY_S` (300), or on refresh. `/api/briefing` also returns the facts it used.
  - The card shows the hour it covers and its age. It marks itself *out of date* when it is old, or when the open-alarm count it quotes no longer matches the console, and then asks for a rewrite (at most once a minute).
- **Ask answers** show when they were answered, the sources in plain words (tool ids only in the tooltip), and links to check them: the alarm queue, or Activity at the window the tool read.

**Wall video.** The browser never talks to ag-vision; the console relays frames at `/api/cams/{cam}/snapshot.jpg`. Viewers share a frame fetched in the last 50 ms.
- Each tile pulls frames in a loop, one request at a time, because browsers allow about 6 connections per host.
- About 10 fps on the local machine, 3 fps for remote viewers.
- The wall pauses on the Activity, Zones and How it works views.
- UI files are served with `Cache-Control: no-cache`.

## Data (Greenplum)

- **Schemas:**
  - `ag_bronze`: `zone_event`, `camera_health`; `clip_out` / `clip`, PXF external tables over the alarm clips on HDFS (`006_clips.sql`, location from `.env`, filled in by `db/apply.py`);
  - `ag_silver`: `track`, `alarm` (with `incident_id`), `alarm_audit`, `handoff`, `zone`, `zone_policy`, `zone_audit`;
  - `ag_gold`: views such as `zone_entry`, `alarm_response` and `fa_hourly`.
- **Roles:** `tw_owner` for DDL, `tw_app` for the apps.
- Fact tables are AO + zstd, `DISTRIBUTED BY` a key that is inside every PK. `INSERT … ON CONFLICT` works.
- Timestamps are `TIMESTAMPTZ` in UTC. Time-window SQL uses `ag_silver.ref_ts()`, never `now()` (MEVA is 2018 footage). No `STRING_AGG … LIMIT`. Poll, don't use LISTEN/NOTIFY.
- The apps use **pg8000** (BSD-3; psycopg2 is LGPL). It autocommits unless you use `pool.tx()`. `db/apply.py` uses psycopg2 as a dev-time tool.

## Models

| Job | Model | Origin / licence | State |
|---|---|---|---|
| Find people | RF-DETR Medium (ONNX, preprocessing in the graph), Triton, TensorRT FP16, 2 copies | Roboflow, US / Apache-2.0 | live |
| Ask | Gemma 4 26B | Google, US / Gemma terms (flagged) | live |
| Follow across cameras | **OSNet-AIN x1.0 (MSMT17)**, chosen by the bake-off; preprocessing and L2 in the graph, Triton `osnet_ain` (CUDA, no TensorRT) | QMUL, UK / MIT code, research-only weights (flagged) | live on cam6 ↔ cam7 |
| Alarm triage (vision check, reasons) | Gemma 4 26B vision; the priority itself is a code rubric | Google, US / Gemma terms (flagged) | live |
| Describe clothing | Gemma 4 26B vision, via the GenAI proxy | Google, US | planned |

Rejected or excluded:
- Ultralytics YOLO (AGPL), and YOLOv7/v9 (GPL).
- YOLOX, TransReID and SOLIDER (PRC).
- NVIDIA ReIdentificationNet: evaluated under its EULA (accepted for evaluation) and scored last on MEVA.

## Measured results (`eval/`)

- **Scaling** (`eval/load/RESULTS.md`; one RTX 5070 Ti, before the 576 px send):
  - about 250 frames/s per GPU with SD frames, and 170 with 1024 px frames;
  - overload slows every camera evenly, with no errors;
  - about 0.05 CPU core per SD camera and 0.23 per 2K camera, about 280 MB per vision process;
  - sizing table for 10–300 cameras. The A100 is `MEASURE`.
- **Prefilter** (`eval/load/RESULTS.md`): 147 of 147 alarms kept on 10 minutes of all loops. 39% of frames skipped, 77% while nobody is in view. One GPU went from 50 to 75 SD cameras at 5 fps.
- **CPU-only detection:** RF-DETR Medium on the 24-core CPU tops out at about 8 frames/s (about 1.6 cameras). Detection stays on the GPU.
- **Re-ID** (`eval/reid_results.md`; MEVID test set, 11 cameras), same-outfit rank-1:
  - OSNet-AIN 54.9;
  - OSNet 29.9;
  - NVIDIA ReID 20–27.

  No model is enough alone, so camera-layout and walking-time limits are required. Choose models on the customer's own footage.
- **Handoff rule** (`eval/handoff_results.md`), calibrated on MEVID: with 5 candidates in the window, 0.65 / 0.10 links the right person 39.7% of the time and a wrong one 2.7%; when the person isn't among them, 10.2% still get a wrong link.
- **Handoff on cam6 ↔ cam7**, offline over the 10-minute loops: 45 links. By eye from one crop each, 23 look right, 8 wrong and 14 can't be told. Precision and recall are `MEASURE` until crossings are hand-labelled.

## Running it (dev)

**A new lab** (someone else's machine): `docs/lab-setup.md`, driven by `scripts/lab_setup.py` (stdlib only; steps `env rabbit venvs footage db check start`, or `all`). The inference server (Triton serving `rfdetr`, optional `osnet_ain`, optional language model) is the lab's own dependency; the guide states the interface Argus expects. Keep it in step when a service, variable or setup step changes.

Python venvs live **outside OneDrive** at `%LOCALAPPDATA%\argus\venvs\{vision,console,reid}`. Set `UV_PROJECT_ENVIRONMENT` before `uv sync`.

```bash
# once: footage, schema
uv run --with av --with pyyaml python eval/fetch_meva.py
uv run --no-project --with psycopg2-binary --with python-dotenv python db/apply.py

# Triton in WSL (keep a WSL session open, or the VM stops and Triton with it)
wsl -d Ubuntu -- bash /mnt/c/Users/sivae/OneDrive/Documents/GitHub/argus/deploy/local/run_triton.sh
wsl -d Ubuntu -- sleep infinity                       # keep-alive, leave running

# apps (repo .env supplies GP_*, AG_RABBIT_URI, TRITON_URL, AG_LLM_*)
cd vision  && $VENV/vision/Scripts/python -m uvicorn ag_vision.app:app --host 127.0.0.1 --port 8090
cd console && $VENV/console/Scripts/python -m ag_console.devsink
cd console && $VENV/console/Scripts/python -m uvicorn ag_console.app:app --host 127.0.0.1 --port 8095   # after vision is up

# checks
python vision/tools/tail_events.py [--from first] [--cam cam2]   # read-only stream tail
python eval/load/run_load.py --cams 10 25 50 --fps 5             # stop the live ag-vision first
python eval/load/prefilter_check.py
cd vision && $VENV/vision/Scripts/python ../eval/handoff_check.py          # handoff path offline; needs Triton, not ag-vision
```

Re-ID model, once: `$VENV/reid/Scripts/python inference/tools/add_reid_preprocess.py <osnet_ain_x1_0_msmt17.onnx> %LOCALAPPDATA%/argus/models/osnet_ain/model.onnx`, then rerun `run_triton.sh`. The threshold calibration is `eval/reid_threshold.py`.

Alarm clips need, once: the PXF extension in `terriwatch` with `GRANT SELECT, INSERT ON PROTOCOL pxf TO tw_owner` (done on the dev cluster; `db/bootstrap.py` does it on a new one), and the HDFS directory owned by the PXF service user (an HDFS admin: `hdfs dfs -mkdir -p /argus-lake/clips && hdfs dfs -chown fusion:hadoop /argus-lake /argus-lake/clips`).

**On Tanzu Platform** (space `argus`, org `demos`): `python deploy/cf/push.py [app ...]`.
- It builds each bundle outside git: the code, and `requirements.txt` from `uv.lock` with every Linux wheel in `vendor/`. `cf push` then skips files the platform already holds.
- **ag-cams** plays the seven MEVA loops as RTSP cameras on `ag-cams.apps.internal:8554`: MediaMTX plus `rtsp_publish.py`, all loops from one instant so cam6 and cam7 stay in step. If any loop or MediaMTX stops, the app exits and the platform restarts them together. The loops (about 1 GB) go up in rounds, see Gotchas.
- **ag-vision** reads them exactly as it reads a real camera (`AG_SOURCE=rtsp`, the `rtsp:` URLs in `cameras.yaml`). One instance per camera: the instance index picks the camera in `cameras.yaml` order, and an instance past the last camera serves none. A new camera is one `cameras.yaml` entry and `cf scale ag-vision -i N`.
- A reader joining an RTSP loop waits up to one keyframe interval (16 s in the MEVA loops) for its first frame.
- Only the console has a public route. `AG_VISION_URL=http://ag-vision.apps.internal:8080` names every instance: the console polls each address the name resolves to and learns from `/cams` which instance serves each camera. `push.py` adds the network policies (console → ag-vision 8080, ag-vision → ag-cams 8554).
- Triton: `python deploy/cf/push.py --triton HOST:8001` sets `TRITON_URL` on ag-vision and restarts it, one instance at a time. Without it the wall plays, but nothing is detected.

Other variables: `AG_CLIP_BUFFER_S`, `AG_CLIP_PRE_S`, `AG_CLIP_POST_S`, `AG_CLIP_ROOT`, `AG_PXF_SERVER`, `AG_DWELL_S`, `AG_SITE_TZ`, `AG_CAMERAS=cam1,cam3`, `AG_SOURCE=file|rtsp`, `AG_JPEG_QUALITY`, `AG_REID=on|off`, `AG_REID_MIN_H`, `AG_REID_THRESHOLD`, `AG_REID_MARGIN`, `AG_BRIEF_EVERY_S`.

## Gotchas (each one cost real time)

- **A full broker stops every alarm without an error.** The streams kept 7 days of events with crops (552k messages on 2026-10-29). RabbitMQ raised a resource alarm and blocked publishers, and ag-vision's publishes hung: people were tracked but no zone event left. The streams are now capped at 2 GB each by the policy `ag-stream-retention` (`deploy/cf/rabbit_policy.py`; a queue's arguments can't change after it is declared). ag-vision logs an error when the broker blocks it. To check: `rabbit_policy.py --show`.
- **WSL stops its VM when no session is open**, and Triton goes with it. Keep `wsl -d Ubuntu -- sleep infinity` running.
- **After the Triton container is replaced, Windows → WSL forwarding of port 8001 can go stale**: HTTP on 8000 answers, gRPC on 8001 connects but never replies. `wsl --shutdown`, then start the keep-alive again; Docker and `ag-triton` come back on their own.
- **Triton exits if any model fails to load**, detection included. `run_triton.sh` passes `--exit-on-error=false`, so a broken re-ID model leaves detection running. Check `curl -X POST localhost:8000/v2/repository/index`.
- **An idle gRPC channel with keepalive pings gets GOAWAY `too_many_pings`** from Triton (harmless, it reconnects). The start-up warm-up channel is closed after use, and the re-ID channel pings only while a call is open.
- **A new frame size makes TensorRT rebuild** while calls queue. That's why everything goes to Triton at 576×576 and warms up first.
- **gRPC shares one TCP connection per address across a process** unless `grpc.use_local_subchannel_pool` is set. A "rebuilt" channel otherwise reuses the stuck connection. Test with a fresh process, which gets a fresh connection.
- **Browsers allow about 6 connections per host.** Long-lived streams (MJPEG) starve the 7th tile. Pull frames instead.
- **An open console tab keeps old JavaScript** across an update. The UI is served `no-cache`; a hard refresh fixes older tabs.
- **ag-vision replays the last zone config at startup.** After renaming a camera ID, re-publish the config before starting ag-vision, or old zones land on the new ID.
- **OneDrive locks files mid-write.** Keep venvs, footage and weights in `%LOCALAPPDATA%`.
- **The foundation has no internet.** Staging hung on pypi.org. `push.py` downloads cp312 manylinux wheels into each bundle's `vendor/`, and the buildpack installs offline.
- **The foundation's load balancer (NSX ALB) cuts off a `cf push` upload after about 500 MB** with a 503 page: a 609 MB ag-vision push died at 82%. The platform keeps files it has received, so `push.py` uploads ag-cams in rounds of at most 300 MB of new video (`--no-start`), then pushes the whole app. Uploads from the workstation run at about 0.5 MB/s.
- **`shutil.copytree` keeps OneDrive's read-only folder attribute**, and Windows then refuses to delete the copy. `push.py` clears it before removing.
- **In shell heredocs, backticks break bash.** Put patch scripts in a file first. With `grep`/`tee` in a pipe, use `--line-buffered`, or the results only show at the end.
- **pg8000 sends a `bytes` parameter about 6x slower than text of the same size** (3 MB: 50 s vs 8 s over the dev VPN, which itself manages about 0.4 MB/s up). Send large binaries as base64 text and `decode(..., 'base64')` in SQL. A client timeout does not cancel the insert: the row may still land.
- **External tables reject `COMMENT ON TABLE`** ("is not a table"), and plpgsql evaluates `'x'::regclass` even after a false `AND`: use `to_regclass()`.
- **PyAV MP4 to `BytesIO`**: `movflags=+faststart` fails at close (it rereads the output); plain MP4 is fine.
- **pg8000 autocommits.** Use `pool.tx()` for multi-statement work. The pool reads `.env` lazily, so call `load_dotenv` first in scripts.

## Coding standards

- Match the surrounding code: type hints, `logging` not `print`, short docstrings that say *why*.
- Config comes only from `cameras.yaml` and `.env`.
- Every source implements the one `frames()` interface. Looped files must always work.
- CF: bind services, don't hardcode them. Greenplum and the GenAI fallback are user-provided services.
- Keep the console a no-build vanilla JS app with vendored assets.
- Tests and evaluation write raw output to `%LOCALAPPDATA%\argus\…`, and commit a short `.md` with the numbers and the date.

## Status and next steps

**Built:**
- seven-camera wall with RTSP support;
- detection, tracking and zones, with the editor and policies;
- alarms with acknowledge / clear and audit;
- dashboard, Ask and Stack views;
- devsink to Greenplum;
- CPU prefilter;
- following across cameras on cam6 ↔ cam7, with incidents, trails and the handoff record;
- alarm triage (Routine / Review / Urgent) with Agree / Disagree, recorded for measurement;
- alarm clips for alarms that need review, on HDFS through Greenplum PXF, playable from the alarm;
- load, re-ID and handoff evaluations.

**Next:**
1. Following, next steps: hand-label crossings on cam6 ↔ cam7 to measure handoff precision and recall; let the security officer confirm or reject a possible match; the gallery in GemFire when the tile lands.
2. The real camera on cam8 when it arrives.
3. The VLM description card (Gemma vision, once per track), IR luminance hedging.
4. FA/h and recall against MEVA ground truth, in Greenplum.
5. SCDF processors to replace `ag-devsink`; Triton on the A100 / Private AI Foundation host for the CF vision apps.
6. The uplink-disconnected rehearsal.

**Alarm clips, next:** the `/argus-lake/clips` directory (HDFS admin); retention (PXF cannot delete, so an HDFS job, plus compacting one-file-per-clip into larger files at scale); clips in the Activity triage log.

**Waiting on the user:**
- the A100 host;
- the GemFire tile;
- the demo date.

## Out of scope

Face recognition, identity resolution, watchlists, cloud APIs, AGPL or GPL dependencies, PRC-origin models, VMS integration (beyond a webhook stub), and multi-host GPU scale-out.
