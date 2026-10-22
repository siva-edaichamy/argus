# PLAN — terriwatch

**Status:** v2 draft, awaiting approval. No application code is written until the user approves this plan.
**History:** v1 came from the sentinel-tdi planning session (`HANDOFF.md`). v2 adds the user's answers from 2026-10-22.

## 1. What it is

terriwatch is a perimeter-monitoring demo for a federal audience. It watches **5 analog camera feeds** and stays silent until a **person** enters a protected zone. Then it raises an alarm card that **describes** the person (clothing colour by day, luminance at night) and follows them **across cameras**. It never identifies anyone.

It runs on open-weight models on a single **NVIDIA A100** host, with **no network at runtime**.

## 2. Settled decisions

| Topic | Decision |
|---|---|
| Use case | Perimeter: *any* person in a protected zone is an alarm |
| Identity | None. No face recognition, watchlist or identity store |
| Cross-camera | Same person, tracked by appearance embedding plus camera topology and transit time. Not by identity |
| Cameras | Analog, digitized by the **customer's existing DVR/NVR re-streaming RTSP** for the eventual deployment. The DVR make and model is `MEASURE` (unknown), and there is no access for now |
| Site | Unknown. Assume cameras **switch to IR at night** and targets are **30–100 m** away. Every site figure is a `MEASURE` placeholder until we have footage |
| VMS | **None. Our UI is the whole demo.** A generic outbound webhook stays as an off-by-default stub |
| Connectivity | Air-gap capable: zero runtime network calls, all weights local and checksummed |
| Licensing | Permissive only (Apache-2.0 / MIT / BSD). **No AGPL**, so no Ultralytics YOLO |
| Model provenance | **US-origin open-weight models only** (user, 2026-10-22). This excludes PRC-origin models (Qwen, InternVL, YOLOX/Megvii) and also non-US models such as Mistral |
| Build/test data | **No customer DVR access for now.** Build and test on public footage (§8a) served as looped files and as simulated RTSP via MediaMTX |
| Ollama (dev) | The shared host from fusion_int and Lynx Eye: `http://10.253.75.12:11434` (set via `env:OLLAMA_BASE_URL`, never hardcoded). The dev workstation has an RTX 5070 Ti (16 GB); the target is the A100 |
| Runtime pattern | Taken from **fusion_int**: FastAPI, Ollama for the local VLM, `config.yaml` with `env:VAR` site values, `.env` gitignored, an offline install bundle |
| UI | **Lynx Eye's visual language** (`lynx_eye/prototype/lane7.html`): dark navy ground, glass cards, Barlow plus IBM Plex Mono, ok/warn/crit tokens, light and dark themes. Simple, intuitive, good-looking. Vanilla HTML/CSS/JS with no build step, and fonts vendored locally (no Google Fonts at runtime) |
| Demo date | **Under 3 weeks** (target: before 2026-11-12, exact date TBD). M0–M3 are core, M4 is a stretch goal, M5 is cut down to what the demo needs |

## 3. Design implications

- **False alarms are the #1 risk.** Animals, foliage, shadows, headlights and rain all trigger detectors. The primary KPI is false alarms per hour (FA/h), ahead of mAP.
- **Night and IR is the main case.** In IR, report **luminance only** ("light top / dark bottom") with `color: unknown`. Never guess a colour.
- **Targets are small.** A person at the fence may be 15–30 px tall at D1/960H, so use higher input resolution or tile the frame for small objects.
- **Analog artifacts.** Deinterlace and denoise before detection. Report coarse colour buckets only.
- **Model outputs are hedged** (borrowed from Lynx Eye's discipline). The VLM states what it can't see ("colour unknown in IR", "partially occluded"), the UI shows confidence, and nothing invents a performance number.

## 4. Model stack (verify each checkpoint's licence in M0)

| Function | Primary | Origin / licence | Fallback |
|---|---|---|---|
| Person detection | **RF-DETR** | Roboflow (US), Apache-2.0* | NVIDIA TAO PeopleNet (NVIDIA, US; robust in IR), Microsoft Florence-2 (MIT) |
| Single-camera tracking | **OC-SORT / BoT-SORT**, our own implementation of the published method | MIT/BSD | — |
| Cross-camera re-ID | Appearance embedding gated by camera topology and transit time. **OSNet is UK-origin**, so it needs a US-origin swap: an NVIDIA TAO ReIdentificationNet or our own model trained on MEVA (`MEASURE`). Fine to defer, since M4 is a stretch goal | — | — |
| Verification and description | **Gemma 3 12B via Ollama** (already on the dev host) | Google, Gemma Terms of Use* | Gemma 4 26B/31B and Llama 3.2 Vision 11B (both on the host), NVIDIA Nemotron 3 (on the host; returned empty output with `format: json` in a first test, needs a look), Phi-4-multimodal (Microsoft, MIT) |
| Colour without ML | k-means in LAB on the upper and lower crop, mapped to named buckets | our own code | — |

\* Gemma and Llama use custom non-OSI licences, so flag them for customer legal review. M0 produces an SBOM and a model provenance table.

**First VLM test (2026-10-22, Gemma 3 12B on the dev host, MEVA frames):**
- It correctly said there was no person in empty daylight, empty indoor and empty IR frames, and flagged the IR frame as `is_infrared: true`. Warm calls took 1.3–4.5 s; the first (cold) call took about 18 s.
- On a **41 px person** crop it could not confirm a person ("image quality too low"). On the full 1920×1072 frame it **hallucinated 6 people** and returned pixel numbers where colours should be.
- **Consequence:** the detector and tracker decide whether to alarm. The VLM only describes, on an **upscaled crop with context**, and **must not veto small targets**. Its false-alarm-filter role applies only above a minimum box height (`MEASURE`, probably 80–100 px). Warm the model at startup.

**VLM rule:** call the VLM **once per new track**, on the best crop, never per frame. It has two jobs:
1. False-alarm filter: is this a person?
2. Structured description JSON, e.g. `{"top":"dark jacket","bottom":"light pants","carrying":"backpack","direction":"east","confidence":"medium","limits":["IR: colour unknown"]}`

## 5. Architecture

```
5 analog cams → customer DVR/NVR (RTSP) │ looped files (dev + demo fallback) │ V4L2 (later)
   [Ingest]    FFmpeg/GStreamer + NVDEC, deinterlace/denoise, auto-reconnect
   [Detect]    RF-DETR (TensorRT FP16), batched across 5 cams, 5–10 fps per cam
   [Track]     per-camera tracker → stable track IDs
   [Zones]     per-camera polygons + tripwires; persistence gate (~1 s dwell)
   [Verify]    Gemma 3 via Ollama: "is this a person?" on one crop per new track
   [Describe]  attributes once per track (colour by day, luminance in IR)
   [Handoff]   topology graph (neighbours + transit time) + OSNet embedding → incident   (M4)
   [Alarm]     NEW → ACKNOWLEDGED → CLEARED; snapshot, 5 s pre / 10 s post clip, audit log
   [UI]        5-tile live wall with overlays + zones, alarm queue, alarm cards,
               incident timeline, zone editor, operator ack
```

**Stack:** Python 3.11, FastAPI, PyTorch → TensorRT, FFmpeg/GStreamer (NVDEC), Ollama, PostgreSQL (events and audit), MediaMTX (WebRTC / LL-HLS to the browser), vanilla JS UI, Docker Compose with the NVIDIA Container Toolkit, on a single A100 host. Each Python service has its own venv managed by `uv`.

## 6. Offline and federal readiness

- No outbound calls and no telemetry at runtime. Fonts, JS libraries and weights are all vendored or bundled and checksummed.
- Offline install bundle: `docker save` tarballs, weights and checksums.
- Local auth with two roles (operator, admin). TLS on the LAN. The audit log of alarms and acks is append-only.
- Configurable clip retention. No face storage and no identity records.
- **Acceptance test:** the full demo runs with the host network physically disabled.

## 7. Milestones for a demo under 3 weeks

| # | Window | Scope | Demo moment |
|---|---|---|---|
| M0 | Oct 22–24 | Repo scaffold, eval footage (MEVA plus our own staged walks), licence and provenance review, SBOM | — |
| M1 | Oct 25–28 | Ingest from files and RTSP + the 5-tile wall in the Lynx Eye style | Live 5-camera wall |
| M2 | Oct 29–Nov 4 | Detect, track, zones, persistence-gated alarms, alarm queue and ack | **Core perimeter alarm** |
| M3 | Nov 5–8 | VLM verification and attributes, IR luminance mode, snapshots and clips, alarm cards | Fewer false alarms; descriptive alarm cards |
| M6 | Nov 9–11 | Air-gap test, offline bundle, demo script, rehearsal | Customer-ready |
| M4 | *stretch* | Cross-camera handoff and incident timeline | Intruder followed from cam 1 to cam 3 |
| M5 | *reduced* | Full hardening (UBI/Iron Bank images, RBAC polish) moves to after the demo. The air-gap test stays in M6 | Night scenario |

## 8. Evaluation targets (all `MEASURE` until we have footage)

- **False alarms per hour** on empty-perimeter footage, day and night (primary KPI).
- **Detection recall by distance** at 10, 30, 60 and 100 m, day and IR.
- **Alarm latency** from zone entry to the UI: target **under 2 s**.
- **Handoff accuracy** on scripted multi-camera walk-throughs (if M4 lands).
- **Data:** the customer's own analog footage if we can get it. The public fallback is **MEVA** (IARPA, CC-BY-4.0, multi-camera).

## 8a. Build and test footage (no customer feed)

| Source | What it gives us | Licence | Use |
|---|---|---|---|
| **MEVA** (Kitware / IARPA): anonymous public S3 bucket `s3://mevadata-public-01`, ~328 h, synchronised multi-camera, site map, person tracks annotated | Outdoor EO at 1920×1072; indoor; **IR camera G474 at 352×240**, which is close to analog CIF resolution and a good proxy for our cameras | **CC-BY-4.0** (confirmed from `mevadata.org/resources/MEVA-data-license.txt`) | **Primary.** We pick 5 cameras from one time window (e.g. 2018-03-07 16:50 at the school site) to make the demo wall. The annotations give FA/h and recall ground truth. Commercial demo use is fine with attribution |
| **VIRAT** (Kitware) | Far-field outdoor surveillance of parking lots and walkways | Licence agreement gated at viratdata.org (check its terms) | Secondary eval only |
| **UNIRI-TID** (Univ. of Rijeka) | LWIR **night walking and running in forest borderland**: the closest match to a perimeter scenario | Licence not confirmed (IEEE DataPort, login needed) | IR eval, if its licence allows |
| Our own staged clips | A person walking a fence line by day and night with a consumer IR camera | Ours | Demo "hero" moments, if time allows |
| Excluded | WILDTRACK, EPFL, MOT20, i.c.sens, LLVIP | Research-only or non-commercial | — |

**Simulated cameras:** MediaMTX re-streams each looped MEVA clip as `rtsp://localhost:8554/cam1..5`. The app always goes through the RTSP code path, so swapping in the customer's DVR later is a config change only. To simulate analog, a preprocessing option downscales to 704×480 and adds interlace and noise.

**No public live streams.** The ones that exist are unreliable, of unknown licence, and break the air-gap story.

## 9. Still open (none of these block M0–M1)

1. The DVR/NVR make and model, and its RTSP URL pattern and sub-stream resolution. Deferred, since there's no customer access for now.
2. Whether the customer can share footage later, especially night fence walks.
3. The exact demo date and venue hardware: is the A100 ours or theirs?

## 10. Out of scope

Face recognition, identity resolution, watchlists, cloud APIs, AGPL dependencies, PRC-origin models, VMS integration (beyond the webhook stub), and multi-host scale-out (DeepStream is the later path).
