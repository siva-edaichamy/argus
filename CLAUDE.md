# CLAUDE.md — terriwatch
## Perimeter Person Detection | Air-gapped Open-Weight Vision Demo (Federal)

Guidance for Claude Code in this repo. `PLAN.md` is the design record and `HANDOFF.md` is the original v1 planning handoff. This file is the operating contract.

**Status:** planning. **Don't write application code until the user explicitly approves `PLAN.md`.**

## Project Purpose

terriwatch watches 5 analog camera feeds on a perimeter and raises an alarm **only when a person is in a protected zone**. The alarm describes the person (clothing colour by day, luminance in IR) and follows them across cameras. **It never identifies anyone.** It runs on open-weight models on one NVIDIA A100, with no network at runtime.

It is a Broadcom/Tanzu demo asset for a federal room, in the same family as `../lynx_eye` and `../fusion_int`.

### Demo Narrative Arc

1. **Quiet wall.** Five live tiles, zones drawn, nothing happening. Wind, animals and headlights don't trigger alarms.
2. **Intrusion.** A person crosses the fence line on cam 1. An alarm card appears in under 2 s with a snapshot, the zone, the time and a description ("dark top, light bottom, backpack, heading east").
3. **Night.** The same scenario in IR. The card says "light top / dark bottom, colour unknown (IR)". It doesn't guess.
4. **Handoff** (stretch goal). The person walks into cam 3's view, and the same incident continues on the timeline.
5. **Operator acts.** Acknowledge, then clear. Every step lands in the audit log.
6. **Pull the cable.** The host network is disconnected and the demo carries on.

## Non-negotiables

- **No identification.** No face recognition, face crops stored as such, watchlists or identity store. Cross-camera linking uses appearance embeddings and topology only, and embeddings expire with the incident.
- **No network at runtime.** No CDN, no Google Fonts, no telemetry, no model download on first run. Vendor everything and checksum the weights.
- **Licences:** Apache-2.0, MIT or BSD only. **No AGPL**, so no `ultralytics` (fusion_int's optional `cv_service.py` uses YOLO; don't copy it). Gemma and Llama licences are flagged for legal review, not hidden.
- **Provenance:** **US-origin open-weight models only.** That means no Qwen, InternVL, YOLOX/Megvii or Mistral, even when the shared Ollama host has them (it has `qwen2.5`, `bdap2.5`, `red-team` (qwen25vl) and `mistral-small3.2`; never select them).
- **Data:** build and test on **MEVA** (CC-BY-4.0; attribute Kitware and IARPA). Don't commit footage. A fetch script pulls it into gitignored `footage/`.
- **Nothing invented** (Lynx Eye's rule). No fabricated FA/h, recall, latency, customer or accreditation claim. Unmeasured figures are written `MEASURE`.
- **Hedged outputs.** The VLM says what it can't see. In IR, colour is `unknown`, never guessed. Don't remove a hedge to make a card read better.
- **VLM once per track, never per frame.**
- **Secrets stay out of git.** Config comes from `config.yaml`, with site values as `env:VAR` resolved from a gitignored `.env`. Ship `.env.example` only. Never hardcode a camera URL, credential or host.

## Tech Stack

| Layer | Choice |
|---|---|
| Language | Python 3.11, `uv` venvs |
| API / backend | FastAPI (pattern from fusion_int) |
| Ingest | FFmpeg / GStreamer with NVDEC. Sources: RTSP (customer DVR/NVR), looped files, V4L2 later |
| Detection | RF-DETR → TensorRT FP16 (fallback: TAO PeopleNet) |
| Tracking | OC-SORT / BoT-SORT, our own implementation |
| Re-ID | OSNet (torchreid) + camera topology gating |
| VLM | Gemma 3 12B via **Ollama** (fallback: Phi-4-multimodal) |
| Store | PostgreSQL: events, alarms, append-only audit |
| Video to browser | MediaMTX (WebRTC / LL-HLS) |
| UI | Vanilla HTML/CSS/JS with no build step, in Lynx Eye's visual language |
| Packaging | Docker Compose + NVIDIA Container Toolkit; offline bundle via `docker save` |

## UI Direction

Match `../lynx_eye/prototype/lane7.html`: dark navy gradient ground (`--bg #141D38`, `--g1`, `--g2`), glass cards, Barlow for UI text, IBM Plex Mono for data, `--ok`/`--warn`/`--crit` status tokens, light and dark themes. Keep it **simple, intuitive and good-looking**: the camera wall dominates, the alarm queue sits on the side, and model or stack detail stays two clicks down. Vendor the fonts as local `woff2` files.

## Directory Layout (proposed; created at M0)

```
terriwatch/
  CLAUDE.md  PLAN.md  HANDOFF.md  README.md  .env.example  config.yaml
  ingest/        source abstraction (rtsp | file | v4l2), decode, preprocess
  vision/        detect, track, zones, describe, reid
  api/           FastAPI app, alarm state machine, SSE/WebSocket to UI
  ui/            static HTML/CSS/JS, vendor/ (fonts, libs)
  db/schema/     PostgreSQL DDL
  models/        weight manifests + checksums (weights themselves gitignored)
  eval/          FA/h, recall-vs-distance, latency harness
  deploy/        docker-compose.yml, offline bundle scripts
  docs/          SBOM, model provenance table, demo script
```

## Coding Standards

- Config comes only from `config.yaml` and `.env`. Use type hints and `logging` (not `print`).
- Every source (RTSP, file or V4L2) implements one `FrameSource` interface. Looped files must always work.
- All timestamps are timezone-aware UTC.
- Don't commit model weights, footage, clips, snapshots or `.env`.
- Every third-party dependency gets an SBOM entry with its licence before it is added.

## Validation Targets (`MEASURE` until measured)

- False alarms per hour on empty-perimeter footage, day and night (primary KPI).
- Recall by distance at 10, 30, 60 and 100 m, day and IR.
- Zone-entry → UI alarm latency under 2 s.
- Handoff accuracy on scripted walk-throughs (M4).
- The full demo passes with the network disconnected.

## Out of Scope (this phase)

Face recognition, identity resolution, watchlists, cloud APIs, AGPL dependencies, PRC-origin models, VMS integration (webhook stub only), multi-host scale-out.
