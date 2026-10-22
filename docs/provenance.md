# Model, data and component provenance

Rule (PLAN §2): permissive licences only; US-origin first, UK/EU second, never PRC-origin.
Status `verify` = the exact checkpoint's licence still has to be read before we ship it.

## Models

| Component | Use | Origin | Licence | Runs on | Status |
|---|---|---|---|---|---|
| RF-DETR (Roboflow) | person detection | US | Apache-2.0 | Triton, A100 | verify the checkpoint |
| NVIDIA TAO PeopleNet | detection fallback (IR) | US | NVIDIA model licence (non-OSI) | Triton, A100 | fallback, legal review |
| OSNet (torchreid, QMUL) | cross-camera re-ID embedding | UK | MIT | Triton, A100 | allowed (second choice) |
| Gemma 4 26B (Google) | person description | US | Gemma Terms of Use (non-OSI) | Ollama via the Tanzu GenAI proxy | legal review |
| Gemma 3 12B (Google) | description fallback | US | Gemma Terms of Use (non-OSI) | Ollama | legal review |
| Llama 3.2 Vision 11B (Meta) | description fallback | US | Llama 3.2 Community Licence (non-OSI) | Ollama | legal review |
| **Excluded:** Qwen, InternVL, YOLOX/Megvii, Ultralytics YOLO | — | PRC / AGPL | — | — | never |

## Data

| Dataset | Use | Licence | Attribution |
|---|---|---|---|
| MEVA, `s3://mevadata-public-01` | simulated cameras + ground truth | CC-BY-4.0 ([licence](http://mevadata.org/resources/MEVA-data-license.txt)) | "MEVA dataset by Kitware Inc. and IARPA", shown on the console's About panel |

## Runtime components

| Component | Where | Licence | Note |
|---|---|---|---|
| NVIDIA Triton Inference Server | A100 | BSD-3 | inference only, no app logic |
| Ollama | A100 | MIT | VLM serving |
| MediaMTX | Tanzu Platform (tw-cams) | MIT | looped RTSP |
| RabbitMQ, SCDF, Spring Boot / Cloud Stream | Tanzu Platform | MPL-2.0 / Apache-2.0 | Tanzu service tiles |
| PyAV / opencv-python wheels | tw-vision | BSD / Apache-2.0, **bundled FFmpeg is LGPL** | decode only. LGPL dynamic linking: flag for legal review |
| PyAV `libx264` | dev-time transcode in `eval/fetch_meva.py` | GPL | **not shipped**: only the transcoded footage is used at runtime |
