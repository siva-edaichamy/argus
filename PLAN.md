# PLAN — Argus

> Renamed from *terriwatch* on 2026-10-23. Infrastructure keeps the original identifiers (CF space, Greenplum database, `tw` prefixes).

**Status:** v3 draft, awaiting approval. No application code is written until the user approves this plan.
**History:** v1 came from the sentinel-tdi planning session (`HANDOFF.md`). v2 added the user's answers. v3 (2026-10-22) moves the pipeline onto the Tanzu stack and adds the test-data and model findings.

## 1. What it is

Argus is a perimeter-monitoring demo for a federal audience. It watches **5 analog camera feeds** and stays silent until a **person** enters a protected zone. Then it raises an alarm card that **describes** the person (clothing colour by day, luminance at night) and follows them **across cameras**. It never identifies anyone.

GPU vision runs on an **NVIDIA A100** host. The event pipeline runs on **Tanzu Platform**: RabbitMQ, Spring Cloud Data Flow, GemFire, Greenplum and Tanzu Data Lake. It needs **no internet at runtime**.

## 2. Settled decisions

| Topic | Decision |
|---|---|
| Use case | Perimeter: *any* person in a protected zone is an alarm |
| Identity | None. No face recognition, watchlist or identity store |
| Cross-camera | Same person, tracked by appearance embedding plus camera topology and transit time. Not by identity. Embeddings expire with the incident |
| Cameras | Analog. The eventual deployment uses the **customer's existing DVR/NVR re-streaming RTSP**. The make and model is `MEASURE`, and there is **no access for now** |
| Build/test data | Public footage (§9), looped and served as simulated RTSP |
| Site | Unknown. Assume **IR at night** and targets **30–100 m** away. Every site figure is `MEASURE` |
| VMS | None. Our UI is the whole demo. An off-by-default webhook stub stays |
| Connectivity | No internet at runtime. The A100 host and the foundation sit in the same enclave and talk to each other; nothing goes outside |
| Licensing | Permissive only (Apache-2.0 / MIT / BSD). **No AGPL**, so no Ultralytics YOLO |
| Model provenance | **US-origin first. UK or European models are an acceptable second choice. PRC-origin models are never used** (Qwen, InternVL, YOLOX/Megvii, …) |
| Platform preference | When there's a choice, prefer **RabbitMQ, SCDF, Tanzu Platform, Tanzu Data Lake, Greenplum and GemFire** over other tools (user, 2026-10-22) |
| Foundation | The **same foundation as fusion_int**: `api.sys.tpcf.vmwaretag.net`, org `demos`, new space `terriwatch` |
| SCDF processors | **Java 21 / Spring Boot 3 / Spring Cloud Stream** (Rabbit binder), deployed as jars. Use SCDF's prebuilt apps (`jdbc-sink`, `geode-sink`, `filter`) where they fit |
| Where logic runs | **All processing logic runs on Tanzu Platform** (user, 2026-10-22). The A100 host is an **inference appliance only**: Ollama for the VLM, plus NVIDIA Triton Inference Server (BSD-3, US) for RF-DETR and OSNet. None of our code runs on it, only model servers and a model repository |
| Vision app | `tw-vision`, Python 3.11 on CF (Python buildpack, vendored wheels). **One instance per camera** (`CF_INSTANCE_INDEX` picks the camera) for decode, tracking, zones, persistence, colour and publishing. It calls Triton over HTTP/gRPC for detection and embedding |
| Camera wall video | CF routes only HTTP/TCP, so no WebRTC (it needs UDP). `tw-vision` serves annotated **MJPEG** (or LL-HLS) over HTTP, at about 1 s latency (`MEASURE`) |
| Simulated cameras | **MediaMTX as a CF app** (binary buildpack) on an internal route, looping MEVA pre-transcoded to 704×480. The customer's DVR later is an egress rule plus a config change |
| **Dev mode until the A100 is assigned** (user, 2026-10-22) | Triton runs on the workstation GPU (RTX 5070 Ti, WSL Ubuntu + Docker). The foundation **can't reach the workstation** (tested: both its Wi-Fi and Tailscale addresses time out), so **`tw-vision` runs on the workstation**, reads the loops as files, and publishes to the CF RabbitMQ by IP (`10.253.196.179:5672`; the key's BOSH hostname doesn't resolve off-platform). Everything downstream runs on Tanzu Platform. Moving to the A100 later is a `cf push` of `tw-vision` plus a new `TRITON_URL` |
| RabbitMQ | 4.2.11 with the `stream_queue` feature enabled. `tw.zone-events` is a **stream queue over AMQP 0.9.1** (`x-queue-type: stream`), so no stream-protocol port (5552, closed) is needed |
| VLM path | The **Tanzu GenAI `ai-models` proxy** (`gemma4:26b` plan), bound to the describe processor. Fallback: direct Ollama `gemma3:12b` as a user-provided service |
| GemFire | The user will **install the Tanzu GemFire tile** on the foundation. We plan for a marketplace binding |
| Clips | Snapshots go in GemFire with a time limit. Recent clips stay on the A100 host's disk for fast playback. A scheduled archive copies them to **Tanzu Data Lake** |
| UI | **Lynx Eye's layout language** (`lynx_eye/prototype/lane7.html`): glass cards, Barlow plus IBM Plex Mono, ok/warn/crit tokens, light and dark themes. Simple, intuitive, good-looking. Vanilla JS with no build step, and fonts vendored |
| Audience and palette (user, 2026-10-22) | The demo is for an agency under the **U.S. Department of State**. Palette from the State ECA Design Guide: Dark Blue `#0A2240` (Pantone 289 C) and Yellow `#E0B624`; confirm against the agency's current brand guide. **Colours only: no State seal or agency marks** (seal use is legally restricted). An original Capitol / Washington Monument silhouette is the American motif |
| Console views (user, 2026-10-22/23) | **Console** (default): three panes. Left *Standby*: cameras with no detections, stepping one every 5 s. Middle *Active*: cameras that see someone, as a carousel rotating every 8 s; an alarmed camera always takes the front and never rotates away; 2+ alarms show side by side. A camera stays active 8 s after its last detection (no pane bouncing). Right: live summary + alarm queue. **Grid**: 5 feeds fill the screen. **Dashboard**: site summary → per-camera drill-down. **Zones**: draw areas / tripwires / exclusions, shared policies, audited. **Stack**: the target architecture for a non-technical audience, drawn as a box-and-arrow diagram (user, 2026-10-23): cameras → Tanzu Platform (the Argus vision app's three stages, Motion Detector → Motion Analyzer → Follow & Check Zones, plus the separate Argus Console) → Tanzu RabbitMQ → Tanzu Data Intelligence (Data Flow, Greenplum, GemFire, Data Lake; analysis runs there), all on VCF, with inference from VCF Private AI Foundation. Target only, no Live/Planned badges, by the user's choice; live numbers on each box. Below it: the models (maker, country, licence), Guardrails, and the live Greenplum record. Highlights: blue = person in view, red = person in a protected zone (alarm), amber = awaiting acknowledgment |
| Agentic AI (user, 2026-10-22) | **One chat agent ("Ask") only**, to query the recorded detections. Read-only: it picks from fixed query tools (`tw_console/agent.py`) and never writes SQL, acts on alarms or identifies anyone. Gemma 4 26B (tool calling; Gemma 3 12B has none), `reasoning_effort=none`. **Not** on the alarm path; no multi-agent system, no incident-analyst agent |
| Activity record | Every zone event, every tracked person (summary at track end) and every alarm decision lands in Greenplum. SCDF `jdbc-sink` is the target; until the foundation API is reachable from the workstation, `tw_console.devsink` stands in (same streams, same tables) |
| Demo date | **Under 3 weeks** (target: before 2026-11-12, exact date TBD) |

### What's on the foundation today (checked 2026-10-22 with `cf marketplace`)

| Need | Available? |
|---|---|
| RabbitMQ | ✅ `p.rabbitmq` / `on-demand-single-node` |
| SCDF | ✅ `dataflow` / `standard` (plus `dataflow-relational` and `dataflow-messaging` proxies) |
| GenAI | ✅ `ai-models`: `granite4.1:30b`, `gemma4:26b`, `nomic-embed-text` |
| Docker apps | ✅ `diego_docker` enabled (not needed for Java processors; it's a fallback) |
| GemFire | ❌ **not in the marketplace.** The user is installing the tile |
| Greenplum | External at `10.253.196.162:5432`, bound as user-provided (the fusion_int pattern) |
| Tanzu Data Lake | External HDFS, reached **only through Greenplum PXF** (PXF server `hdfs`, the fusion_int pattern) |

## 3. Design implications

- **False alarms are the #1 risk.** Animals, foliage, shadows, headlights and rain all trigger detectors. The primary KPI is false alarms per hour (FA/h).
- **Night and IR is the main case.** In IR, report **luminance only** with `color: unknown`. Never guess a colour.
- **Targets are small.** A person may be 15–30 px tall at D1/960H, so use higher input resolution or tiling.
- **Analog artifacts.** Deinterlace and denoise before detection. Report coarse colour buckets only.
- **Alarm first, describe second.** The VLM takes 1–5 s warm and about 18 s cold, so the alarm is raised before the description and the card fills in a moment later. This keeps the under-2 s alarm target independent of the VLM.
- **Video never goes through RabbitMQ.** Only events and metadata (boxes, track IDs, crops as references) go on the bus. Video reaches the browser over WebRTC from MediaMTX on the A100 host.
- **Hedged outputs** (Lynx Eye's discipline). The VLM states what it can't see, and nothing invents a performance number.

## 4. Model stack (verify each checkpoint's licence in M0)

| Function | Primary | Origin / licence | Fallback |
|---|---|---|---|
| Person detection | **RF-DETR** | Roboflow (US), Apache-2.0* | NVIDIA TAO PeopleNet (US; robust in IR), Microsoft Florence-2 (US, MIT) |
| Single-camera tracking | **OC-SORT / BoT-SORT**, our own implementation | MIT/BSD | — |
| Cross-camera re-ID | **OSNet** (torchreid), gated by topology and transit time | QMUL (UK), MIT. Allowed under the "UK/EU second choice" rule | NVIDIA TAO ReIdentificationNet (US, NVIDIA licence) |
| Description VLM | **Gemma 4 26B** via the Tanzu GenAI proxy | Google (US), Gemma Terms of Use* | Gemma 3 12B (tested), Llama 3.2 Vision 11B, Nemotron 3 (all on the Ollama host), Mistral Small 3.2 (France, second choice) |
| Colour without ML | k-means in LAB on the upper and lower crop, mapped to named buckets | our own code | — |

\* Gemma and Llama use custom non-OSI licences, so flag them for customer legal review. M0 produces an SBOM and a model provenance table.

**First VLM test (2026-10-22, Gemma 3 12B on Ollama at `10.253.75.12`, MEVA frames):**
- It correctly said there was no person in empty daylight, indoor and IR frames, and it flagged IR correctly. Warm calls took 1.3–4.5 s; the cold call took about 18 s.
- It could not confirm a **41 px person** from the crop. On the full 1920×1072 frame it **hallucinated 6 people**.
- **Consequence:** the detector and tracker decide whether to alarm. The VLM only describes, on an upscaled crop with context, and must not veto small targets. Its false-alarm-filter role applies only above a minimum box height (`MEASURE`, probably 80–100 px). Warm the model at startup.

**VLM rule:** call the VLM **once per new track**, never per frame. It returns structured JSON, e.g. `{"top":"dark jacket","bottom":"light pants","carrying":"backpack","direction":"east","confidence":"medium","limits":["IR: colour unknown"]}`.

**First detector measurements (2026-10-22, RF-DETR Medium on Triton 26.09, RTX 5070 Ti, ONNX Runtime + TensorRT EP):**
- **8.2 ms of GPU time per frame.** A serial round trip from Windows to WSL over gRPC takes 36 ms.
- **201 frames/s with 5 cameras in parallel.** We need 50, so there's four times the headroom.
- Frames go to Triton as raw uint8 at D1 (1 MB), with resize and normalisation folded into the ONNX graph. Sending floats would be 4 MB, about 200 MB/s for 5 cameras.
- **Spot check on the outdoor cameras:** people found at 16–39 px tall on the walkways camera (cam2), and the person in the thermal frame (cam5). The precision/recall run against MEVA ground truth is still `MEASURE`.
- Triton 26.09 expects **driver 615.71 or newer**. The workstation has 610.88; it runs, with a compatibility warning. The lab A100 needs a current driver.

## 5. Architecture

```
 TANZU PLATFORM  (org demos / space terriwatch) ── all processing logic ──────────────────────────────
  tw-cams (MediaMTX, binary buildpack)   rtsp://tw-cams.apps.internal:8554/cam1..5   (looped MEVA @704×480)
        │ RTSP over the internal route
  tw-vision ×5 instances (Python)  decode → [Triton: RF-DETR] → tracker → zones + ~1 s persistence
        │                          → best crop → [Triton: OSNet] → colour k-means → publish zone-event
        │                          → annotated MJPEG for the wall; snapshot + clip ring buffer
        ▼
  RabbitMQ (p.rabbitmq)   tw.zone-events (stream, replayable) · tw.alarms · tw.commands
        ▼
  SCDF stream "terriwatch"  (Java / Spring Cloud Stream)
     rabbit ─▶ tw-alarm ─▶ tw-describe ─▶ tw-correlate
                 │            │ GenAI proxy (ai-models: gemma4:26b) → Ollama on the A100
                 │            └─▶ GemFire (parked: in-memory AlarmStore / ReidGallery until the tile lands)
                 └─ tap ─▶ jdbc-sink ─▶ Greenplum  tw_bronze → tw_silver → tw_gold
  tw-console (FastAPI + Lynx-style UI)   SSE alarms, ack/clear → tw.commands → audit

 A100 HOST ── inference appliance only, no app logic ──────────────────────────────────────────────────
  Triton Inference Server (RF-DETR TensorRT FP16, OSNet)      Ollama (Gemma 4 / Gemma 3)

 Greenplum ── PXF ──▶ Tanzu Data Lake (HDFS): bronze/clip archive, MEVA ground truth for eval
```

**Where each technology does real work:**

| Tech | Role in Argus |
|---|---|
| **RabbitMQ** | The event bus between the edge and the platform. `tw.zone-events` as a **stream** (replayable, so "rerun last night's events" is a demo moment); `tw.alarms` for live fan-out to the console; ack/clear commands |
| **SCDF** | The alarm pipeline as a visible, composable stream. Operators see it in the SCDF dashboard, and the describe step can be swapped (VLM A for VLM B) without touching the edge |
| **Tanzu Platform** | Hosts the SCDF apps, `tw-console`, the service bindings and the GenAI proxy |
| **GemFire** | Hot state: the `alarms` region (state machine NEW → ACK → CLEARED, with a continuous query pushing to the console), `tracks` (time-limited), `snapshots` (time-limited), `camera_health`, and the **re-ID vector gallery** with a time limit equal to the incident window. Fallback if the vector extension isn't available: in-memory cosine matching inside `tw-correlate` |
| **Greenplum** | The system of record and analytics. Medallion: `tw_bronze.zone_event` → `tw_silver.track / incident / alarm / alarm_audit` (append-only) → `tw_gold.fa_hourly / recall_by_distance / latency`. **The evaluation runs in the database**, against MEVA ground truth read from the Data Lake |
| **Tanzu Data Lake** | Long-term archive (bronze events, archived clips) and the MEVA annotation ground truth. Reached through Greenplum PXF only (the fusion_int pattern) |

Greenplum conventions apply: AO + zstd fact tables, `DISTRIBUTED BY` a natural key that's part of every PK, `TIMESTAMPTZ` in UTC, no `NOW()` in time-window SQL (use a reference-timestamp helper, since MEVA is 2018 footage).

**Stack summary:**
- **Edge:** Python 3.11 (`uv`), PyTorch → TensorRT, FFmpeg/GStreamer with NVDEC, MediaMTX.
- **Platform:** JDK 21, Spring Boot 3, Spring Cloud Stream with the Rabbit binder, Spring AI's OpenAI-compatible client for the GenAI proxy, Spring Data for GemFire, Maven wrapper.
- **Console:** FastAPI with a vanilla JS UI.

## 6. Offline and federal readiness

- No outbound internet at runtime. Fonts, JS libraries and weights are vendored and checksummed. SCDF app jars are served from inside the foundation (a static app or internal Maven repo), not Maven Central.
- Edge install bundle: `docker save` tarballs, weights and checksums.
- Console auth with two roles (operator, admin), TLS, and an append-only audit log in Greenplum.
- Configurable clip retention. No face storage and no identity records.
- **Acceptance test:** the full demo runs with the lab's internet uplink disconnected.

## 7. Milestones for a demo under 3 weeks

| # | Window | Scope | Demo moment |
|---|---|---|---|
| M0 | Oct 22–24 | Repo scaffold; MEVA fetch script and choice of 5 cameras; licence and provenance table. CF space `terriwatch` with `p.rabbitmq`, `dataflow` and `ai-models` instances, **after the user's OK**. Check that the GenAI proxy passes images through. Install JDK 21 and Maven. Greenplum `tw_*` schemas | — |
| M1 | Oct 25–28 | MediaMTX looped RTSP; `tw-vision` ingest; `tw-console` on CF with the 5-tile wall in the Lynx Eye style; camera health | Live 5-camera wall |
| M2 | Oct 29–Nov 4 | Detect, track, zones, persistence on the edge → RabbitMQ → SCDF `tw-alarm` → GemFire alarms → console queue and ack; `jdbc-sink` to Greenplum | **Core perimeter alarm** |
| M3 | Nov 5–8 | `tw-describe` via the GenAI proxy; IR luminance mode; snapshots and clips; alarm cards; Gold FA/h and recall in Greenplum against MEVA ground truth | Descriptive alarm cards; "measured in-database" |
| M6 | Nov 9–11 | Uplink-disconnected test, demo script, rehearsal | Customer-ready |
| M4 | *stretch* | `tw-correlate` with the GemFire vector gallery; incident timeline across cameras | Intruder followed from cam 1 to cam 3 |
| M5 | *post-demo* | Scheduled clip archive to the Data Lake, hardened images, RBAC polish | — |

**GemFire dependency:** M2 needs the tile **by Oct 29**. Until then, `tw-alarm` keeps state in memory behind a `AlarmStore` interface, so the GemFire swap is a binding change.

## 8. Evaluation targets (all `MEASURE` until measured)

- **False alarms per hour** on empty-perimeter footage, day and night (primary KPI).
- **Detection recall by distance** at 10, 30, 60 and 100 m, day and IR.
- **Alarm latency** from zone entry to the console: target **under 2 s**. The description arrives later and is measured separately.
- **Handoff accuracy** on multi-camera walk-throughs (if M4 lands).

## 9. Build and test footage (no customer feed)

| Source | What it gives us | Licence | Use |
|---|---|---|---|
| **MEVA** (Kitware / IARPA), public S3 bucket `s3://mevadata-public-01` | About 328 h of synchronised multi-camera footage with a site map and annotated person tracks. Outdoor EO at 1920×1072 (e.g. G328, a perimeter-like lawn and parking lot); **IR camera G474 at 352×240**, close to analog CIF resolution | **CC-BY-4.0** (confirmed) | **Primary.** Pick 5 cameras from one time window to make the demo wall. The annotations are the FA/h and recall ground truth |
| VIRAT (Kitware) | Far-field outdoor surveillance | Licence agreement gated | Secondary eval only |
| UNIRI-TID | LWIR night walking near a forest border | Licence not confirmed | IR eval, if its licence allows |
| Our own staged clips | A person walking a fence by day and night | Ours | Hero moments, if time allows |
| Excluded | WILDTRACK, EPFL, MOT20, i.c.sens, LLVIP | Research-only or non-commercial | — |

**Simulated cameras:** MediaMTX re-streams the looped MEVA clips as `rtsp://<edge>:8554/cam1..5`. The app always goes through the RTSP code path, so swapping in the customer's DVR later is a config change only. An analog-simulation option downscales to 704×480 and adds interlace and noise.

## 10. Risks

| Risk | Mitigation |
|---|---|
| The GemFire tile isn't installed by Oct 29 | Use the `AlarmStore` / `ReidGallery` interfaces with in-memory implementations |
| The GemFire tile lacks the vector extension | Use in-memory cosine matching in `tw-correlate` (only an M4 stretch item needs it) |
| The GenAI proxy strips images or can't take multimodal input | Bind direct Ollama (`gemma3:12b`) as a user-provided service. Checked in M0 |
| No JDK or Maven on the workstation | Install Temurin 21 with winget and use the Maven wrapper in the repo (M0) |
| SCDF can't reach Maven Central from the air gap | Host the jars on a static CF app and register them by HTTP URL |
| CF apps can't reach the A100's Triton or Ollama ports | Add an application security group (ASG) for the A100 host. The GenAI proxy already reaches Ollama |
| CPU decode on Diego cells is too slow | Pre-transcode to 704×480 and sample at 5–10 fps. Size the instances to 1–2 GB memory (`MEASURE`) |
| The MJPEG wall looks choppy | Use LL-HLS from `tw-cams` through an HTTP route, with overlays drawn client-side from SSE boxes |
| 3 weeks is tight for two languages and five services | M4 and M5 are already cut. The Java processors stay thin, and the logic that needs per-frame data stays in Python on the edge |

## 11. Still open

1. Which A100 host we use, and whether it can reach `10.253.196.162` (Greenplum) and the foundation's RabbitMQ.
2. The DVR/NVR make and model (deferred, since there's no customer access).
3. The exact demo date and venue: our lab foundation, or a booth?

## 12. Out of scope

Face recognition, identity resolution, watchlists, cloud APIs, AGPL dependencies, PRC-origin models, VMS integration (beyond the webhook stub), and multi-host GPU scale-out (DeepStream is the later path).
