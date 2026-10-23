# PLAN — Argus

The design record: what Argus is, the decisions it rests on and why, and what remains. `CLAUDE.md` / `AGENTS.md` is the operating contract (how to work in the repo, how to run it). Measured results live in `eval/`.

**Status (2026-10-23).** The plan is approved and building. The perimeter alarm, console, dashboard, zone editor, Ask and Stack views run end to end in dev on seven cameras, and cross-camera following (M4) runs on cam6 ↔ cam7. The clothing description card (M3) is next.

## 1. What it is

Argus is a perimeter-monitoring demo for an agency under the **U.S. Department of State**. It is a Broadcom/Tanzu asset in the same family as `lynx_eye` and `fusion_int`.

- It watches perimeter cameras and stays quiet until a **person** is inside a protected zone. Then it raises an alarm.
- It **describes** the person and can **follow them across cameras**. It **never identifies anyone**.
- Inference is open-weight models on an NVIDIA GPU (target: VCF Private AI Foundation, an A100). All logic runs on **Tanzu Platform**. The record and the analysis live in **Tanzu Data Intelligence**. Everything runs on **VMware Cloud Foundation**, with no internet at runtime.

## 2. Settled decisions

| Topic | Decision | Why |
|---|---|---|
| Use case | Any person in a protected zone is an alarm. Nothing else is | Perimeter rule. False alarms are the #1 risk |
| Identity | None: no face recognition, watchlist or identity store | Federal sensitivity; the demo's core promise |
| Cross-camera | Same person, linked by an appearance fingerprint plus camera layout and walking time. Fingerprints expire with the incident | Follow without identifying. The bake-off showed appearance alone isn't enough (§6) |
| Licences | Apache-2.0 / MIT / BSD only. No AGPL or GPL in shipped code. Non-OSI terms (Gemma, NVIDIA EULA, research-only weights, LGPL FFmpeg, OFL fonts) are flagged in `docs/provenance.md` | Customer legal review |
| Model origin | US first, UK/EU second, **never PRC-origin** | Federal customer |
| Platform | RabbitMQ, SCDF, Tanzu Platform, Tanzu Data Lake, Greenplum, GemFire wherever there's a choice | It's a Tanzu demo, so each piece does real work |
| Where logic runs | **All processing on Tanzu Platform.** The GPU host is an inference appliance only (Triton and the language-model server) | Clean split. The GPU host carries no app code |
| Vision app | `ag-vision`: one instance per camera (decode, prefilter, detect, track, zones, publish) | Scales by instance; one camera's failure stays its own |
| Event bus | RabbitMQ **stream queues** over AMQP 0.9.1. **Video never goes over the bus**, only events | Replayable ("rerun last night"); the bus stays small |
| Record and analysis | Greenplum medallion (`ag_bronze` → `ag_silver` → `ag_gold`). The analysis runs in the database | Compute goes to the data |
| Pipeline | SCDF stream (Java 21 / Spring Cloud Stream) with prebuilt `jdbc-sink`. `ag_console.devsink` stands in until the foundation is reachable | Visible, composable pipeline |
| Hot state | GemFire for open alarms, live tracks and the re-ID gallery (time-limited). In memory until the tile is installed | Behind an interface, so the swap is a binding |
| Language model | **One** read-only chat agent ("Ask") over the recorded detections. It picks from fixed query tools and never writes SQL, acts on alarms or identifies anyone. A clothing description once per track (planned). Never on the alarm path | Useful, safe, honest. No multi-agent system |
| Cameras | Any RTSP camera (per-camera `source: rtsp`, URL in `.env`). Files loop for test footage. Wide frames are scaled down | One code path for simulated and real cameras |
| Build and test data | **MEVA** (CC-BY-4.0), looped as cameras. Our own staged clips for hero moments if time allows | No customer footage available |
| Console | FastAPI plus vanilla JS, no build step, fonts vendored. **Console** (standby / active / alarms panes), **Grid**, **Dashboard** with drill-down, **Zones** editor, **Stack** architecture view | Simple to run in an air gap |
| Look | Lynx Eye's layout language. The State ECA palette, Dark Blue `#0A2240` and Yellow `#E0B624`: **colours only, no seal or agency marks**. An original Capitol / Washington Monument silhouette | Seal use is legally restricted |
| Stack view | The **target** deployment as a box-and-arrow diagram with live numbers, no Live/Planned badges, plus models and Guardrails | For a non-technical audience. The presenter covers what's a dev stand-in |
| Zones | Area (dwell), tripwire (directional crossing), exclusion (ignored region). Shared **policies** (schedule, dwell, minimum size and score) can apply across cameras. Every change is audited | Defining "protected" is the heart of a perimeter product |
| GPU efficiency | Detector frames sent at the model's 576×576. An optional **CPU motion prefilter** skips frames with no motion near a zone | Measured gains, no lost alarms (§6) |

## 3. Design principles

- **False alarms first.** Animals, foliage, shadows, headlights and busy roads trigger detectors. Zones, policies, exclusions and dwell exist for this. The primary KPI is false alarms per hour.
- **Night is a main case.** In IR, report luminance only and say colour is `unknown`. Never guess.
- **Small targets.** Perimeter people may be 15–40 px tall, so higher-resolution cameras keep more pixels per person. Re-ID crops come from the full-resolution frame.
- **Alarm first, describe second.** The language model never delays an alarm.
- **Hedge, don't invent.** Unmeasured numbers are `MEASURE`. Every result quotes its run.

## 4. Architecture

```
Cameras (RTSP) ─▶ Tanzu Platform ────────────────────────────────────────── on VMware Cloud Foundation
                   Argus vision app ×N (one per camera):
                     Motion Detector (CPU prefilter) ─▶ Motion Analyzer (person detection) ─▶ Follow & Check Zones
                   Argus Console: wall, alarms, dashboard, zones, Ask, Stack (relays camera frames to browsers)
                       │ zone events, tracks                          ▲ alarm decisions, zone config
                       ▼                                              │
                   Tanzu RabbitMQ  ag.zone-events · ag.tracks · ag.alarm-events · ag.config (streams)
                       ▼
                   Tanzu Data Intelligence
                     Data Flow (SCDF): rabbit ─▶ alarm / describe / correlate processors ─▶ jdbc-sink
                     Greenplum: ag_bronze → ag_silver → ag_gold (analysis, audit, Ask queries)
                     GemFire: open alarms, live tracks, re-ID gallery (time-limited)
                     Tanzu Data Lake: long-term archive, through Greenplum PXF
                   VCF Private AI Foundation with NVIDIA:
                     Triton (RF-DETR, OSNet-AIN) · language model (Gemma 4 26B)
```

**Dev today:**
- ag-vision and ag-console run on the workstation, and Triton runs in WSL on its RTX 5070 Ti.
- RabbitMQ (on the foundation) and Greenplum are live.
- `devsink` stands in for SCDF. Ask uses an Ollama host.
- GemFire and the Data Lake are not built.
- The foundation's app and API DNS doesn't resolve from the workstation, which blocks `cf push`.

## 5. Models

| Job | Model | Origin / licence | Notes |
|---|---|---|---|
| Person detection | **RF-DETR Medium**, ONNX with preprocessing folded into the graph, Triton, TensorRT FP16, 2 copies | Roboflow (US), Apache-2.0 | Live |
| Single-camera tracking | Our own IoU + constant-velocity tracker (OC-SORT-style) | Ours | Live |
| Cross-camera re-ID | **OSNet-AIN x1.0 (MSMT17)** | QMUL (UK), MIT code; weights trained on a research-only dataset (flagged) | Chosen by the bake-off (§6). Live on cam6 ↔ cam7 |
| Ask | **Gemma 4 26B**, tool calling, `reasoning_effort=none` | Google (US), Gemma terms (flagged) | Live |
| Clothing description | Gemma 4 26B vision, once per track, structured JSON with stated limits | Google (US) | Planned. Must not veto small targets (it can't confirm a 41 px person) |
| Colour without ML | k-means in LAB on the upper and lower crop | Ours | Planned |

**Not used:**
- Ultralytics YOLO (AGPL), YOLOv7/v9 (GPL).
- YOLOX, TransReID, SOLIDER, Qwen, InternVL (PRC).
- NVIDIA ReIdentificationNet: evaluated and scored last on MEVA.
- A CPU-only detector: about 1.6 cameras per 24-core CPU.

## 6. What has been measured (`eval/`)

| Question | Result | Source |
|---|---|---|
| Cameras per GPU | About 250 frames/s per RTX 5070 Ti (SD), 170 at 1024 px. Overload slows every camera evenly, with no errors. CPU about 0.05 core per SD camera and 0.23 per 2K camera. Sizing table for 10–300 cameras. Measured before the 576 px send | `eval/load/RESULTS.md` |
| CPU prefilter | 147 of 147 alarms kept. 39% of frames skipped (77% when nobody is in view). One GPU: 50 → 75 SD cameras at 5 fps | `eval/load/RESULTS.md` |
| 576 px client-side resize | 96–99% the same detections. The differences are 12–33 px people at the 0.35 threshold | commit `9a7a2bf` |
| Re-ID model | Same-outfit rank-1 on MEVID (11 cameras): OSNet-AIN 54.9, OSNet 29.9, NVIDIA ReID 20–27 | `eval/reid_results.md` |
| Handoff footage | The MEVA bus lot G341 → station entrance G506 (cam6 → cam7) share the most people; their views meet. Timing and position alone can't link people in that busy scene | `eval/reid_research.md` |
| Handoff rule | Similarity ≥ 0.65 and 0.10 ahead of the runner-up. With 5 candidates in the window: right person 39.7%, wrong 2.7%, no link otherwise; a wrong link 10.2% of the time when the person isn't there | `eval/handoff_results.md` |
| Handoff on cam6 ↔ cam7 | 45 links in 10 minutes offline. By eye from one crop each: 23 look right, 8 wrong, 14 can't tell | `eval/handoff_results.md` |

**Still `MEASURE`:**
- false alarms per hour (day and IR);
- recall by distance (10 / 30 / 60 / 100 m);
- zone-entry → console latency (target under 2 s; observed about 0.05–0.07 s after the dwell in dev);
- handoff precision and recall on cam6 ↔ cam7 (needs hand-labelled crossings);
- A100 throughput;
- the full demo with the uplink disconnected.

For a customer site, the honest next step is a model bake-off and walking-time calibration on **their** cameras, using a short labelled walk-through with consenting staff.

## 7. Milestones

| # | Scope | State |
|---|---|---|
| M0 | Repo, MEVA fetch, provenance, Greenplum schemas, foundation services | done |
| M1 | Looped cameras, ag-vision ingest, console wall, camera health, RTSP cameras | done |
| M2 | Detect → track → zones → RabbitMQ → alarms → console; record in Greenplum; zone editor and policies; dashboard; Ask; Stack | done (devsink in place of SCDF) |
| M4 | **Cross-camera following** on cam6 ↔ cam7: OSNet-AIN fingerprints from the camera's own crops, early and at track end; matching limited by camera layout and walking time; one incident across cameras with a trail; fingerprints dropped with the window or the incident | **done** (2026-10-23); next: labelled crossings, officer confirm/reject |
| M3 | Clothing description card (Gemma vision), IR luminance hedging, snapshots and clips; FA/h and recall in Greenplum against MEVA ground truth | **next** |
| M5 | SCDF processors, `cf push` of both apps, GemFire binding, A100 / Private AI Foundation host | when the foundation is reachable and the hosts are assigned |
| M6 | Uplink-disconnected rehearsal, demo script | before the demo |

## 8. Risks

| Risk | Mitigation |
|---|---|
| False alarms on busy scenes | Zones, exclusions, dwell, minimum size and score, schedules. Measure FA/h on empty footage |
| Re-ID links the wrong person | Camera-layout and walking-time limits first; a confidence threshold; show "possible same person" rather than asserting it |
| The foundation stays unreachable from the workstation | Dev mode keeps the whole demo running locally against the live RabbitMQ and Greenplum |
| The GemFire tile is late | In-memory stores behind the same interfaces |
| The GenAI proxy can't take images | Bind a direct Ollama service as a user-provided service |
| Shared links can't reach ag-vision | The console relays camera frames. Viewers outside the machine get 3 fps |
| Tunnel bandwidth caps (ngrok) | Remote frame rate is reduced; a full wall at 10 fps is 5–7 MB/s per viewer |
| WSL or gRPC stalls in dev | Keep-alive session, one channel per camera with its own connection, own deadlines, warm-up |

## 9. Open questions

1. Which A100 / Private AI Foundation host, and its network path to Greenplum and RabbitMQ.
2. The fix for foundation DNS from the workstation, needed for `cf push` and SCDF.
3. The GemFire tile installation date.
4. The demo date and venue.
5. MEVID's licence (confirm with Kitware before shipping anything derived from it), and legal review of the flagged licences.
6. The customer's cameras: make, resolution and placement, for the bake-off and walking-time calibration.

## 10. Out of scope

Face recognition, identity resolution, watchlists, cloud APIs, AGPL or GPL dependencies, PRC-origin models, VMS integration (beyond a webhook stub), and multi-host GPU scale-out.
