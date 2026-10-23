# Camera scaling: load test results

Run 2026-10-22 on the dev workstation: one **RTX 5070 Ti** (16 GB), an Intel Core Ultra 9 285 (24 cores) and 32 GB of RAM. These are the measured numbers behind "how many cameras does this take?". They are **approximate planning figures for one workstation-class GPU**. The A100 figure is `MEASURE`.

## How it was measured

`eval/load/run_load.py` starts N simulated cameras. Each one runs the **real tw-vision worker code**: decode, Triton call, tracking, zones, wall JPEG. They loop either MEVA footage or a 2K clip.

- Cameras are spread over processes the way Tanzu Platform spreads them over instances.
- The bus is a null publisher, so no load-test event reaches RabbitMQ or Greenplum.
- Each scenario warms up for 20–60 s, then measures for 40 s.
- GPU use comes from `nvidia-smi`; Triton queue and compute times come from Triton's metrics.
- A camera "keeps up" when it delivers at least 90% of its target frame rate.
- Raw rows are in `%LOCALAPPDATA%/terriwatch/loadtest/results.jsonl` (not committed).

Model as built: RF-DETR Medium, ONNX Runtime with TensorRT FP16, two copies on the GPU, one frame per call (no batching).

## Results

**SD / analog cameras (704×480, the MEVA loops)**

| Cameras | Target fps | Delivered fps (mean) | Keeping up | GPU frames/s | GPU busy | Triton queue | Vision CPU cores |
|---|---|---|---|---|---|---|---|
| 10 | 5 | 4.98 | 100% | 50 | 16% | 0.3 ms | 0.42 |
| 25 | 5 | 4.99 | 100% | 125 | 38% | 0.7 ms | 1.12 |
| 50 | 5 | 4.96 | 100% (at the limit) | 248 | 83% | 162 ms | 2.52 |
| 100 | 5 | 2.49 | 0% | 248 | 83% | 377 ms | 2.51 |
| 200 | 5 | 1.24 | 0% | 247 | 83% | 784 ms | 2.66 |
| 10 | 10 | 10.0 | 100% | 100 | 25% | 0.6 ms | 0.66 |
| 25 | 10 | 9.98 | 100% (at the limit) | 249 | 84% | 51 ms | 1.82 |
| 50 | 10 | 5.06 | 0% | 253 | 85% | 172 ms | 1.89 |

**2K IP cameras (2560×1440 H.264, 15 fps, 4 Mbit/s), one camera per process**

| Cameras | Sent to GPU as | Delivered fps (mean) | Keeping up | GPU frames/s | Vision CPU cores | Notes |
|---|---|---|---|---|---|---|
| 10 | full 2K frame (code before this test) | 0.08 | 0% | ~0 | — | 12 s round trips, timeouts: **broken** |
| 10 | scaled to 1024×576 | 4.99 | 100% | 50 | 1.73 | now the default (`TW_MAX_WIDTH`) |
| 25 | scaled to 1024×576 | 4.99 | 100% | 125 | 5.66 | GPU 53% busy |
| 45 | scaled to 1024×576 | 3.80 | 0% | 171 | 9.92 | GPU server queue builds |

## What it shows

1. **The GPU is the limit, and it is set by frames per second, not by camera count.** As built, one RTX 5070 Ti serves about **250 frames/s** of SD video and about **170 frames/s** of 1024-px video. Larger frames cost more to send and resize. Per camera, the cost is just its frame rate: 50 cameras at 5 fps is the same load as 25 at 10 fps.
2. **Overload degrades evenly instead of failing.** Past the limit every camera slows by the same share (200 SD cameras at 5 fps all ran at 1.2 fps). There were no errors and no camera dropped out. Alarms still fire, only with a coarser frame rate and up to ~0.8 s of queueing.
3. **CPU is cheap.** Per camera, at 5 fps:
   - SD: about 0.05 core.
   - 2K: about 0.23 core, because every 15 fps frame has to be decoded to pick out 5.

   Triton itself uses about 0.007–0.01 core per frame/s. Each vision process uses about 280 MB of RAM.
4. **Python needs one camera per process for 2K.** Five 2K cameras in one process were held to one core by Python's GIL and fell behind. The production design (one tw-vision instance per camera on Tanzu Platform) avoids this.
5. **Full-size 2K frames broke the pipeline.** That is fixed: frames wider than `TW_MAX_WIDTH` (default 1024) are now scaled down while decoding. The detector resizes to 576 anyway, so no detection detail is lost.
6. **Network to the GPU becomes the next issue at scale.** A raw 1024×576 frame is 1.7 MB, so one camera at 5 fps sends about **69 Mbit/s** to the inference appliance. The same frame as a JPEG (q90) is about 128 KB, around 5 Mbit/s. Beyond a few dozen cameras over a real network, send JPEG and decode it on the GPU (nvJPEG or DALI).

## Sizing estimate

Assumptions:
- Perimeter cameras at **5 fps**. A walking person moves about 0.3 m between frames, and a 1 s dwell still sees five frames.
- A GPU is planned at **80% of its measured limit**: 40 SD or 27 2K cameras per RTX 5070 Ti-class GPU, as built.
- CPU and RAM include about 30% headroom.
- The A100 is **`MEASURE`**. Until it is measured, plan one A100 as equal to one RTX 5070 Ti. That is a placeholder, not a claim. Video memory is not the limit: two model copies use about 3 GB.

**2K IP cameras (the likely case for a modern perimeter)**

| Cameras | GPUs, as built | Vision service (cores / RAM) | Inference host CPU | Camera streams in | Frames to GPU, raw → JPEG |
|---|---|---|---|---|---|
| 10 | 1 | 3 cores / 3 GB | 0.6 core | 40 Mbit/s | 0.7 → 0.05 Gbit/s |
| 25 | 1 | 8 / 8 GB | 1.5 | 100 Mbit/s | 1.7 → 0.13 |
| 50 | 2 | 15 / 15 GB | 3 | 200 Mbit/s | 3.5 → 0.26 |
| 100 | 4 | 30 / 30 GB | 6 | 400 Mbit/s | 6.9 → 0.5 |
| 200 | 8 | 60 / 60 GB | 12 | 0.8 Gbit/s | 13.8 → 1.0 |
| 300 | 12 | 90 / 90 GB | 18 | 1.2 Gbit/s | 20.7 → 1.5 |

**SD / analog cameras through an encoder (704×480)**

| Cameras | 10 | 25 | 50 | 100 | 200 | 300 |
|---|---|---|---|---|---|---|
| GPUs, as built | 1 | 1 | 2 | 3 | 5 | 8 |
| Vision service cores | 1 | 2 | 4 | 7 | 14 | 21 |

Camera bitrates assume 4 Mbit/s per 2K stream (our clip). Real cameras range about 2–8 Mbit/s, and H.265 roughly halves it.

**The rest of the platform:**
- RabbitMQ, Greenplum, the console and the Ask agent carry **events, not video**, a few per person per camera. They are not the constraint at these sizes. That is an estimate; their load was not part of this test.
- The console wall can't show 300 live videos. Idle cameras would show a periodic snapshot, with live video only for the cameras that are alarming.

## Ways to fit more cameras on each GPU

| Change | Expected effect | Effort |
|---|---|---|
| 5 fps instead of the dev default of 10 | 2× cameras per GPU (measured above) | config |
| Send JPEG, decode on the GPU | ~13× less network; lets the GPU sit on another host at scale | moderate |
| Dynamic batching (re-export the model with a batch dimension) | usually a large throughput gain for detectors: `MEASURE` | moderate |
| CPU motion prefilter | built, `TW_PREFILTER=on`: measured below | done |
| Smaller RF-DETR (Small or Nano, also Apache-2.0) | faster but less accurate at range: `MEASURE` recall first | low |

## CPU motion prefilter (`TW_PREFILTER=on`)

Run 2026-10-23. Off by default; turn it on for every camera with `TW_PREFILTER=on`, or per camera with `prefilter: on|off` in `cameras.yaml`.

**How it works.** Each frame is shrunk to about 160 px, compared with a slowly learned background, and the changed pixels are counted. There is no model, and it costs about **1 ms of CPU per frame**.

A frame is sent to the GPU when any of these is true:
- something moved in or near a zone (within 15% of the frame around it);
- someone is already being tracked, so a person standing still is never dropped;
- 2 s have passed since the last detection (a safety net).

Motion inside exclusion zones is ignored.

**Does it lose alarms?** `eval/load/prefilter_check.py` replays the full 10-minute loop of all five cameras at 5 fps. It compares zone alarms with the prefilter off and on, using the same detections and the zones drawn in the console.

| Camera | Frames skipped | Nobody in view | Skipped while nobody in view | Alarms off → on | Missed | Extra |
|---|---|---|---|---|---|---|
| cam1 lawn | 1.4% | 28% | 4.5% | 83 → 83 | 0 | 0 |
| cam2 walkways | 0% | 0% | — | 54 → 54 | 0 | 0 |
| cam3 loading | 89.6% | 100% | 89.6% | 0 → 0 | 0 | 0 |
| cam4 side path | 80.4% | 92.5% | 86.9% | 2 → 2 | 0 | 0 |
| cam5 thermal | 22.9% | 31% | 69.8% | 8 → 8 | 0 | 0 |
| **All** | **39.0%** | 50% | **76.8%** | **147 → 147** | **0** | **0** |

Notes on the table:
- All matched alarms fired on the same frame.
- cam1 skips little even with nobody in view: its enlarged zone covers most of the picture, and trees and slight camera shake register as motion. That is the safe failure, because the frame just goes to the GPU.
- At 5 fps with a 2 s heartbeat, the most a camera can skip is 90%, which cam3 reaches.

**Load test with the prefilter on** (SD footage, 5 fps, same harness as above):

| Cameras | Prefilter | Skipped | Keeping up | GPU frames/s | GPU busy | Triton queue |
|---|---|---|---|---|---|---|
| 50 | off | — | 100% (at the limit) | 248 | 83% | 162 ms |
| 50 | on | 40% | 100% | 159 | 60% | 3.5 ms |
| 75 | on | 41% | 100% (at the limit) | 224 | 80% | 187 ms |
| 100 | on | 47% | 40% | 221 | 80% | 268 ms |

On the MEVA campus footage, where people are almost always walking through, the prefilter lifts one GPU from **50 to 75 SD cameras** at 5 fps. CPU use did not change measurably.

**Estimate for a quiet perimeter.** The GPU load per camera is about the share of time someone is in view, plus about 23% of the rest. The 23% is the measured share of empty frames that still went to the GPU.
- With people in view 10% of the time, a camera needs about 0.3 of its full GPU load, so **about 3× the cameras per GPU**.
- A busy gate gains almost nothing.

This is an estimate from the measured skip rates, not a measured quiet-site run.
