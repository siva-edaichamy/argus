# Following across cameras: match rule and first check on cam6 → cam7

Run 2026-10-23. The deployed model throughout: OSNet-AIN x1.0 (MSMT17) with preprocessing and L2 in the graph (`inference/tools/add_reid_preprocess.py`). A person's fingerprint is the mean of up to 8 crop fingerprints, renormalised.

## 1. Match rule, calibrated on MEVID (`eval/reid_threshold.py`)

MEVID test split: 1,754 tracklets, 8 crops each. Identity = (person, outfit), cross-camera pairs only.

- Cosine similarity, same person: median **0.69**. Different people: median **0.54**, 99th percentile **0.76**.
- At 0.65, 61.5% of same-person pairs and 10.3% of different-person pairs score above.

**Gated handoff**: after camera layout and walking time, the matcher picks among a few candidates. The simulation used 10 random draws per query. Each draw is either the right person among *k* candidates ("present"), or *k* other people ("absent"). The rule: link the best candidate if it scores ≥ T and beats the runner-up by ≥ margin.

| k | T | margin | present: right | present: wrong | present: no link | absent: wrong link |
|---|---|---|---|---|---|---|
| 3 | 0.65 | 0.10 | 48.6% | 2.3% | 49.2% | 12.0% |
| **5** | **0.65** | **0.10** | **39.7%** | **2.7%** | **57.6%** | **10.2%** |
| 10 | 0.65 | 0.10 | 30.9% | 2.7% | 66.4% | 7.8% |
| 5 | 0.65 | 0.00 | 60.6% | 14.7% | 24.7% | 35.8% |
| 5 | 0.70 | 0.10 | 34.7% | 2.2% | 63.1% | 7.0% |

**Defaults: `AG_REID_THRESHOLD=0.65`, `AG_REID_MARGIN=0.10`.**
- The rule favours *no link* over a wrong link.
- The margin matters more than the threshold. Without it, wrong links rise about fivefold.
- When the person really went somewhere else, about 1 in 10 still gets a wrong link. That is why the console says "possibly".

Full output: `%LOCALAPPDATA%/argus/research/reid_threshold.jsonl`.

## 2. The live path offline on the cam6/cam7 loops (`eval/handoff_check.py`)

The live code ran on 10 minutes of each loop at 10 fps: RF-DETR, the tracker, the worker's crop sampling, OSNet-AIN on Triton, and the console's matcher with the `cameras.yaml` window (−10 s to +60 s).

| | cam6 (bus lot) | cam7 (station entrance) |
|---|---|---|
| Tracks fingerprinted | 179 | 163 |
| Fingerprint messages (early + final) | 311 | 278 |

**45 links in 10 minutes.**
- Walking times −7 s to +56 s. Most are within ±8 s, because the two views meet at the parked cars.
- Similarity 0.65–0.91.

**Checked by eye** from the best crop of each side (one person, one picture each, so it is a rough check):

| Looks like the same person | Looks like a different person | Can't tell from one crop |
|---|---|---|
| 23 | 8 | 14 |

The "can't tell" column covers small or blurred figures, groups, and 5 links with no crop for the sheet.

This scene is hard: a busy bus station, high-mounted cameras, many people in dark winter clothes. There is no ground truth for crossings: MEVID gives identities but no timestamps (`eval/reid_research.md`). **Handoff precision and recall here are `MEASURE`**, pending a hand-labelled set of crossings.

Pictures of every link (left: leaving, right: arriving): `%LOCALAPPDATA%/argus/research/handoff_check/`.

## What it means for the demo

- Following works on this footage often enough to show. It is a *possible* match, and the console words it that way. The security officer confirms on the video.
- A wrong link costs a wrong line on the timeline, never an alarm. Alarms don't depend on following.
- On the customer's footage, the walking window and the threshold are the first things to tune. Then the model itself (`eval/reid_results.md`).
