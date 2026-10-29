# Model, data and component provenance

Rule (PLAN §2): permissive licences only; US-origin first, UK/EU second, never PRC-origin.
Status `verify` = the exact checkpoint's licence still has to be read before we ship it.

## Models

| Component | Use | Origin | Licence | Runs on | Status |
|---|---|---|---|---|---|
| RF-DETR (Roboflow) | person detection | US | Apache-2.0 | Triton, A100 | verify the checkpoint |
| NVIDIA TAO PeopleNet | detection fallback (IR) | US | NVIDIA model licence (non-OSI) | Triton, A100 | fallback, legal review |
| **OSNet-AIN x1.0, MSMT17** (torchreid, QMUL) | following a person across cameras (appearance fingerprint, never identity) | UK | MIT code; weights trained on MSMT17 (**research-only dataset**) | Triton (`osnet_ain`), A100 | **in use** (chosen by the bake-off); weights flagged for legal review |
| Gemma 4 26B (Google) | Ask, shift briefing, alarm triage (vision check of the crop + wording the reasons); person description planned | US | Gemma Terms of Use (non-OSI) | Ollama via the Tanzu GenAI proxy | legal review |
| Gemma 3 12B (Google) | description fallback | US | Gemma Terms of Use (non-OSI) | Ollama | legal review |
| Llama 3.2 Vision 11B (Meta) | description fallback | US | Llama 3.2 Community Licence (non-OSI) | Ollama | legal review |
| **Excluded:** Qwen, InternVL, YOLOX/Megvii, Ultralytics YOLO | — | PRC / AGPL | — | — | never |

## Re-ID models evaluated (2026-10-23, `eval/reid_results.md`)

OSNet-AIN is now in the runtime path (above); the rest were evaluation only. The deployed file is `%LOCALAPPDATA%/argus/models/osnet_ain/model.onnx`, built from the zoo weights by `inference/tools/add_reid_preprocess.py`, with its `.sha256` checked by `deploy/local/run_triton.sh`. Files and SHA-256 sums are in `%LOCALAPPDATA%/argus/models/reid/*/SHA256SUMS`.

| Model | Maker / origin | Code licence | Weights | Source | Status |
|---|---|---|---|---|---|
| OSNet-AIN x1.0, MSMT17 | QMUL, UK | MIT (deep-person-reid) | trained on MSMT17 (**research-only dataset**): flag for legal review | torchreid model zoo (Google Drive) | **best on MEVID**; in use |
| OSNet x1.0, Market-1501 | QMUL, UK | MIT | trained on Market-1501 (research-only) | torchreid model zoo | evaluated |
| ReIdentificationNet ResNet-50, deployable_v1.2 | NVIDIA, US | — | NVIDIA Model EULA, **accepted by the user for evaluation, 2026-10-23**; card says "ready for commercial use" | NGC `nvidia/tao/reidentificationnet` | evaluated |
| ReIdentificationNet Transformer Swin-Tiny / Swin-Base, deployable_v1.0 | NVIDIA, US | — | NVIDIA Model EULA (accepted for evaluation, 2026-10-23) | NGC `nvidia/tao/reidentificationnet_transformer` | evaluated |

## Data

| Dataset | Use | Licence | Attribution |
|---|---|---|---|
| MEVA, `s3://mevadata-public-01` | simulated cameras + ground truth | CC-BY-4.0 ([licence](http://mevadata.org/resources/MEVA-data-license.txt)) | "MEVA dataset by Kitware Inc. and IARPA", shown in the console's alarm panel footer |
| MEVID annotations + test crops (Kitware) | re-ID evaluation only, kept in `%LOCALAPPDATA%` | **not stated**: confirm with Kitware before shipping anything derived from it | Davila et al., WACV 2023 |

## Runtime components

| Component | Where | Licence | Note |
|---|---|---|---|
| NVIDIA Triton Inference Server | A100 | BSD-3 | inference only, no app logic |
| Ollama | A100 | MIT | VLM serving |
| MediaMTX v1.21.1 | Tanzu Platform (ag-cams); dev RTSP test (`deploy/local/mediamtx-test.yml`) | MIT | looped RTSP. Windows build verified by GitHub sha256 digest. Linux build for ag-cams (`mediamtx_v1.21.1_linux_amd64.tar.gz`, sha256 653abc672a3e693f8d3b2717752492fdcfb8072291ec108d03d3dd857411b0ee, matches GitHub's digest, 2026-10-29) in `%LOCALAPPDATA%\argus\tools\mediamtx-linux`, pushed with its LICENSE, never in git |
| RabbitMQ, SCDF, Spring Boot / Cloud Stream | Tanzu Platform | MPL-2.0 / Apache-2.0 | Tanzu service tiles |
| RabbitMQ Docker image `rabbitmq:4.2-management` (Docker Official Image) | lab setup (`scripts/lab_setup.py rabbit`), when the lab has no broker; the hub-and-spoke demo's site broker (`site/run_site.py rabbit`, container `ag-site-rabbit`, one vhost per site) | MPL-2.0 | not used where a broker exists. A real site runs RabbitMQ from its own platform (VCF Edge / Tanzu RabbitMQ) |
| PyAV / opencv-python wheels | ag-vision | BSD / Apache-2.0, **bundled FFmpeg is LGPL** | decode only. LGPL dynamic linking: flag for legal review |
| FastAPI, Uvicorn, pika, python-dotenv | ag-console, ag-vision | MIT / BSD-3 / BSD-3 / BSD-3 | |
| Barlow, IBM Plex Mono fonts | ag-console (`ui/vendor/fonts`, checksummed) | SIL OFL 1.1 | vendored woff2; OFL texts alongside. OFL is a font licence, not Apache/MIT/BSD: flag for review |
| PyAV `libx264` | dev-time transcode in `eval/fetch_meva.py` | GPL | **not shipped**: only the transcoded footage is used at runtime |
