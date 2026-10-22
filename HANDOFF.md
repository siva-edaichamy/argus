# HANDOFF — Perimeter Person Detection Demo (Federal)

> Received 2026-10-22 from Claude Code session `session_0144UiPeUFSC3ynvnnQ4qiVj` (sentinel-tdi).

**Status:** Planning complete (v1). **No application code has been written.**
**Next step for the receiving session:** create the new repo, commit `PLAN.md` + `CLAUDE.md` derived from this doc, resolve the open questions with the user, and get explicit plan approval before writing any app code.

## 1. What the user asked for
- A **video demo application** that continuously monitors **5 camera feeds**.
- **Alert only when a person is detected.** Silence otherwise.
- Describe the person (e.g. **clothing color**) — **not identify them**.
- **Follow the person across cameras** when they move between views.
- Use ML / **open-weight models** that run on **NVIDIA A100** GPUs.
- Must run **fully locally, with or without internet**.
- **New project in its own git repo** (not inside Sentinel-TDI).
- User asked to go through planning first — **don't build code until approved**.

## 2. Context and decisions already made
| Topic | Decision |
|---|---|
| Customer / audience | **Federal** customer demo |
| Use case | **Perimeter monitoring** — *any* person in a protected zone is an alarm |
| Identity | **No identification.** No face recognition, no watchlists, no identity store |
| Cross-camera | Yes — track the *same person* across cameras via appearance + camera topology (not identity) |
| Cameras | **Analog** (CVBS/AHD/TVI/CVI) — needs a digitizing path (see §4) |
| Connectivity | **Air-gap capable** — zero runtime network calls |
| Licensing | **Permissive only** (Apache-2.0 / MIT / BSD). **No AGPL** → Ultralytics YOLO excluded |
| Model provenance | Avoid PRC-origin models (Qwen, InternVL, YOLOX/Megvii — Megvii is on the US Entity List). Prefer US/allied origin |

**Unresolved reference:** the user said "refer to **Fusion INT** and **Lynx Eye**". Neither is in the user's accessible GitHub repos nor in the Sentinel-TDI codebase. Still unknown whether these are repos, products, or competitors. **Ask again.**

## 3. Design implications of "perimeter + analog + federal"
- **False alarms are the #1 risk** (animals, foliage, shadows, headlights, rain). FA/hour is the primary KPI, ahead of raw mAP.
- **Night/IR is the main case.** Analog cameras go monochrome in IR → report **luminance only** ("light top / dark bottom"), mark `color: unknown`. Never guess color.
- **Small, distant targets.** Fence-line persons may be 15–30 px tall at D1/960H → tune for small-object detection (higher input res / tiling).
- **Analog artifacts:** interlacing, noise, low res, poor color → deinterlace + denoise in preprocessing; report coarse color buckets only.
- Face-level detail is unrealistic at analog resolution anyway — reinforces the no-identity scope.

## 4. Analog ingest options
| Option | Notes |
|---|---|
| **A. Existing DVR/NVR re-streaming RTSP** | Preferred if the customer has one — zero new hardware |
| **B. Analog→IP encoders** (Axis, Hikvision, etc.) | Clean RTSP per camera; costs hardware |
| **C. Capture card** (Magewell, Blackmagic, 4–8ch PCIe/USB) | Lowest latency; `/dev/video*` on the GPU host |

App must accept **RTSP, V4L2 capture devices, and looped files** behind one abstraction. Looped files are mandatory for development and as a demo fallback.

## 5. Recommended model stack (verify licenses before committing)
| Function | Primary | Origin / License | Fallback |
|---|---|---|---|
| Person detection | **RF-DETR** | Roboflow (US), Apache-2.0* | NVIDIA TAO **PeopleNet** (NVIDIA model license; good IR robustness) |
| Single-camera tracking | **BoT-SORT / OC-SORT** (own impl. of published methods) | MIT/BSD | DeepStream NvDCF |
| Cross-camera re-ID | **OSNet** (torchreid) + camera-topology / transit-time gating | QMUL (UK), MIT | — |
| Verification + description VLM | **Gemma 3 12B** | Google, Gemma Terms of Use* | Phi-4-multimodal (Microsoft, MIT), Llama 3.2 Vision 11B (Meta, Llama license*) |
| Color fallback (no ML) | k-means in LAB on upper/lower crop → named-color buckets | own code | — |

\* Confirm exact license per checkpoint (some RF-DETR variants may differ; Gemma/Llama are custom non-OSI licenses — flag for customer legal review). Produce an SBOM + model provenance table as milestone M0 output.

**VLM usage rule:** called **once per new track** on the best crop — never per frame. Two jobs: (1) "Is this a person?" false-alarm filter, (2) structured description JSON, e.g. `{"top":"dark jacket","bottom":"light pants","carrying":"backpack","direction":"east"}`.

## 6. Architecture
```
5 analog cams → DVR/NVR RTSP | encoder | capture card | looped files
   [Ingest]    NVDEC decode, deinterlace/denoise, auto-reconnect
   [Detect]    RF-DETR (TensorRT FP16), batched across 5 cams, 5–10 fps/cam
   [Track]     per-camera tracker → stable track IDs
   [Zones]     per-camera polygons + tripwires; persistence gate (N frames / ~1s dwell)
   [Verify]    VLM "is this a person?" on one crop per new track
   [Describe]  attributes once per track (color only in daylight; luminance in IR)
   [Handoff]   camera topology graph (neighbors + transit time) + OSNet embedding → incident
   [Alarm]     NEW → ACKNOWLEDGED → CLEARED; snapshot, 5s pre / 10s post clip, audit log
   [UI]        5-tile live wall w/ overlays + zones, alarm queue, incident timeline,
               zone editor, operator ack
```
**Stack:** Python 3.11, FastAPI, PyTorch → TensorRT, GStreamer/FFmpeg (NVDEC), local VLM via vLLM or Ollama, PostgreSQL (events/audit), MediaMTX (WebRTC/LL-HLS), React UI, Docker Compose + NVIDIA Container Toolkit, single A100 host. Scale-up path: NVIDIA DeepStream.

## 7. Offline / federal readiness
- No outbound calls at runtime; no telemetry; all weights local (checksummed).
- Offline install bundle (`docker save` tarballs + weights + checksums).
- Hardened base images (UBI; Iron Bank if required).
- Local auth + RBAC (operator / admin), TLS on LAN, immutable audit log of alarms and acks.
- Configurable clip-retention policy. No face storage, no identity records.
- Acceptance test: full demo with the host network **physically disabled**.

## 8. Milestones
| # | Scope | Demo moment |
|---|---|---|
| M0 | Repo scaffold, sample/eval footage, license + provenance review, SBOM | — |
| M1 | Multi-source ingest (file/RTSP/V4L2) + 5-tile grid UI | Live 5-camera wall |
| M2 | Detect + track + zones + persistence-gated alarms | **Core perimeter alarm** |
| M3 | VLM verification + attributes; snapshots/clips | Fewer false alarms; descriptive alarm cards |
| M4 | Cross-camera handoff + incident timeline | Intruder followed cam 1 → cam 3 |
| M5 | Night/IR tuning, hardening, offline bundle, air-gap test | Night scenario |
| M6 | Demo script + rehearsal on customer hardware | Customer-ready |

## 9. Evaluation
- **False alarms / hour** on empty-perimeter footage, day and night (primary KPI).
- **Detection recall vs. distance** (10 / 30 / 60 / 100 m), day vs. IR.
- **Alarm latency** zone-entry → UI: target **< 2 s**.
- **Handoff accuracy** on scripted multi-camera walk-throughs.
- Data: ideally footage from the customer's own analog cameras (incl. night fence walks). Public fallback: **MEVA** (IARPA, CC-BY-4.0, multi-camera).

## 10. Open questions for the user
1. **Repo name** (suggested: `perimeter-sentinel` or `sentinel-vision`); who creates it.
2. **Camera hardware:** existing DVR/NVR (make/model)? Or plan for encoders / capture card?
3. **Site:** camera-to-fence distances; do cameras switch to IR at night?
4. **VMS integration:** Milestone / Genetec / Avigilon alarm forwarding needed, or is our UI the whole demo?
5. **Fusion INT / Lynx Eye:** what are they and how should they shape the demo?
6. **Demo date:** decides whether M4/M5 are in scope or stretch.
7. Confirm stack: Python/FastAPI backend + React UI.

## 11. Instructions for the receiving session
1. Read this doc fully. Don't re-open decisions in §2 unless the user does.
2. Ask the §10 questions (batch them; recommend defaults).
3. Once the repo exists: commit `PLAN.md` (this plan, updated with answers) and a `CLAUDE.md` in the style of `siva-edaichamy/Sentinel-TDI/CLAUDE.md` (purpose, narrative arc, tech stack table, config-from-env, directory layout, coding standards, validation targets, out-of-scope).
4. Do **not** write application code until the user explicitly approves the plan.
5. Out of scope: face recognition, identity resolution, watchlists, cloud APIs, AGPL deps, PRC-origin models.
