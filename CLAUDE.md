# Argus — agent operating contract
## Perimeter Person Detection | Air-gapped Open-Weight Vision Demo (Federal)

Guidance for coding agents (Claude Code, Codex) in this repo. `PLAN.md` is the design record and `HANDOFF.md` is the original v1 planning handoff. This file is the operating contract.

`CLAUDE.md` and `AGENTS.md` are **byte-identical**: Claude Code auto-loads the first, Codex reads the second. A pre-commit hook (`scripts/check_agent_doc_sync.sh`, installed by `sh scripts/install_hooks.sh` once per clone) refuses a commit where they differ. Edit one, then `cp CLAUDE.md AGENTS.md`.

**Name:** the product is **Argus** (renamed from *terriwatch* on 2026-10-23). Infrastructure keeps the original identifiers, so don't rename them: the repo folder, CF space `terriwatch`, Greenplum database `terriwatch`, the `tw_*` schemas and roles, `tw.*` queues, `tw-*` apps and services, `TW_*` env vars and `%LOCALAPPDATA%\terriwatch`.

**Division of labour:** Claude Code writes the code; Codex reviews and tests it. Review findings go back to the author as issues or notes, not as silent rewrites.

**Status:** `PLAN.md` approved 2026-10-21; building (M2: vision pipeline done, SCDF stream and console next).

## Project Purpose

Argus watches 5 analog camera feeds on a perimeter and raises an alarm **only when a person is in a protected zone**. The alarm describes the person (clothing colour by day, luminance in IR) and follows them across cameras. **It never identifies anyone.** It runs on open-weight models on one NVIDIA A100, with no network at runtime.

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
- **Provenance:** US-origin models first. UK or European models are an acceptable second choice (e.g. OSNet, Mistral). **PRC-origin models are never used**: no Qwen, InternVL or YOLOX/Megvii, even though the shared Ollama host has `qwen2.5`, `bdap2.5` and `red-team` (qwen25vl).
- **Platform preference:** when there's a choice, prefer RabbitMQ, SCDF, Tanzu Platform, Tanzu Data Lake, Greenplum and GemFire. Video never goes over RabbitMQ; only events do.
- **Data:** build and test on **MEVA** (CC-BY-4.0; attribute Kitware and IARPA). Don't commit footage. A fetch script pulls it into gitignored `footage/`.
- **Nothing invented** (Lynx Eye's rule). No fabricated FA/h, recall, latency, customer or accreditation claim. Unmeasured figures are written `MEASURE`.
- **Hedged outputs.** The VLM says what it can't see. In IR, colour is `unknown`, never guessed. Don't remove a hedge to make a card read better.
- **VLM once per track, never per frame.**
- **Secrets stay out of git.** Config comes from `config.yaml`, with site values as `env:VAR` resolved from a gitignored `.env`. Ship `.env.example` only. Never hardcode a camera URL, credential or host.

## Tech Stack

| Layer | Choice |
|---|---|
| Where logic runs | **All processing logic runs on Tanzu Platform.** The A100 is an inference appliance only (Triton + Ollama); none of our code runs on it |
| Vision | `tw-vision`, Python 3.11 on CF, one instance per camera: decode, tracking, zones, persistence, colour, publishing. It calls Triton for RF-DETR (TensorRT FP16) and OSNet |
| Cameras (simulated) | `tw-cams`: MediaMTX on CF (binary buildpack), looping MEVA at 704×480 on an internal route |
| Event bus | **Tanzu RabbitMQ** (`p.rabbitmq`): `tw.zone-events` stream, `tw.alarms` |
| Pipeline | **SCDF** stream `terriwatch`: `tw-alarm`, `tw-describe`, `tw-correlate` in **Java 21 / Spring Boot 3 / Spring Cloud Stream**, plus prebuilt `jdbc-sink` |
| VLM | Gemma 4 26B via the **Tanzu GenAI `ai-models` proxy** (fallback: direct Ollama `gemma3:12b` at `env:OLLAMA_BASE_URL`) |
| Hot state | **Tanzu GemFire**: alarms, tracks, snapshots, camera health, re-ID vector gallery (time-limited) |
| Record / analytics | **Greenplum** `tw_bronze` / `tw_silver` / `tw_gold`; evaluation runs in the database |
| Archive | **Tanzu Data Lake** (HDFS), reached only through Greenplum PXF |
| Console | `tw-console`: FastAPI + vanilla JS on Tanzu Platform (Python buildpack), in Lynx Eye's visual language |
| Foundation | `api.sys.tpcf.vmwaretag.net`, org `demos`, space `terriwatch` |

## UI Direction

Match `../lynx_eye/prototype/lane7.html`: dark navy gradient ground (`--bg #141D38`, `--g1`, `--g2`), glass cards, Barlow for UI text, IBM Plex Mono for data, `--ok`/`--warn`/`--crit` status tokens, light and dark themes. Keep it **simple, intuitive and good-looking**: the camera wall dominates, the alarm queue sits on the side, and model or stack detail stays two clicks down. Vendor the fonts as local `woff2` files.

## Directory Layout (proposed; created at M0)

```
terriwatch/
  CLAUDE.md  AGENTS.md  PLAN.md  HANDOFF.md  README.md  .env.example
  vision/        tw-vision (CF app): ingest (rtsp|file), Triton client, track, zones, publish
  cams/          tw-cams (CF app): MediaMTX + looped-RTSP config
  inference/     A100 appliance: Triton model repository manifests + checksums (weights gitignored)
  stream/        Java 21 / Spring Cloud Stream, Maven multi-module
    tw-alarm/  tw-describe/  tw-correlate/  tw-common/
    terriwatch.stream   SCDF stream definition
  console/       FastAPI + static UI (ui/vendor holds fonts and libs), CF manifest
  db/schema/     Greenplum DDL: tw_bronze, tw_silver, tw_gold, PXF external tables
  eval/          footage fetch (MEVA), FA/h, recall-vs-distance, latency
  deploy/        CF manifests, service-creation script, edge docker-compose, offline bundle
  docs/          SBOM, model provenance table, demo script
```

## Coding Standards

- Python venvs live **outside OneDrive** (OneDrive locks files mid-install): `export UV_PROJECT_ENVIRONMENT="$LOCALAPPDATA/terriwatch/venvs/<project>"` before `uv sync`. Same for footage and weights (`%LOCALAPPDATA%\terriwatch\`).
- Dev Triton runs in WSL Ubuntu (`deploy/local/run_triton.sh`). WSL stops its VM when no session is open, so keep one open (`wsl -d Ubuntu -- sleep infinity`). Call Triton over **gRPC** (the HTTP client isn't thread-safe and is about 15 ms slower per call).
- Config comes only from `config.yaml` and `.env`. Use type hints and `logging` (not `print`).
- Every source (RTSP, file or V4L2) implements one `FrameSource` interface. Looped files must always work.
- All timestamps are timezone-aware UTC (`TIMESTAMPTZ`). Time-window SQL uses a reference-timestamp helper, never `NOW()`, because MEVA is 2018 footage.
- Greenplum: AO + zstd fact tables; `DISTRIBUTED BY` a natural key that's in every PK; no `STRING_AGG … LIMIT`; poll, don't use LISTEN/NOTIFY. Never `DROP` an object Argus didn't create.
- CF: bind services, don't hardcode them. Greenplum and the GenAI fallback are user-provided services. Creating spaces or services on the shared foundation needs the user's OK first.
- Alarm before description. Nothing on the alarm path waits for the VLM.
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
