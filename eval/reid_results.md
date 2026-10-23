# Re-ID bake-off: which appearance model follows a person across MEVA cameras?

Run 2026-10-23 with `eval/reid_bakeoff.py` on **MEVID's test split**: 54 people, 1,754 tracklets, 11 MEVA cameras, 316 queries. No model was trained or tuned on MEVID or MEVA; every number is what the model does out of the box on footage like ours.

**How it was scored.** Each tracklet is 8 evenly spaced crops at 256×128, embedded and averaged into one vector. Queries are ranked against all other tracklets by cosine similarity. A match of the same identity on the same camera doesn't count, so every hit is a cross-camera match.
- **Rank-1**: the top match is the right person.
- **mAP**: how high all the right matches rank.
- **Standard**: MEVID's protocol. The same person may be in different clothes.
- **Same outfit**: (person, outfit) is the identity, and the same person in other clothes is left out. This is the Argus handoff case.

Speed is CPU time per crop: Intel Core Ultra 9 285, ONNX Runtime, 12 threads, batches of 64.

| Model | Maker | Standard rank-1 | Standard mAP | Same-outfit rank-1 | Same-outfit rank-5 | Same-outfit mAP | CPU ms / crop |
|---|---|---|---|---|---|---|---|
| **OSNet-AIN x1.0 (MSMT17)** | QMUL (UK) | **51.6** | **21.9** | **54.9** | **67.0** | **32.7** | 12.7 |
| OSNet x1.0 (Market-1501) | QMUL (UK) | 28.2 | 12.2 | 29.9 | 47.2 | 16.5 | 8.2 |
| NVIDIA ReIdentificationNet ResNet-50 | NVIDIA (US) | 25.0 | 8.7 | 26.7 | 39.2 | 12.7 | 19.4 |
| NVIDIA ReIdentificationNet Swin-Base | NVIDIA (US) | 21.5 | 7.0 | 24.0 | 35.1 | 9.3 | 95.8 |
| NVIDIA ReIdentificationNet Swin-Tiny | NVIDIA (US) | 18.7 | 7.3 | 20.5 | 31.9 | 9.8 | 37.1 |

## What it shows

1. **OSNet-AIN is the clear winner**, roughly twice the next model on every measure. It is the variant built to cope with cameras unlike its training data (instance normalisation). That generalisation, not model size, is what this footage rewards.
2. **The benchmark leaders lose here.** NVIDIA's models report about 95% rank-1 on Market-1501, their training set, but score 19–25% on MEVA. The larger Swin Transformers do no better than the ResNet-50. All three NVIDIA models are trained on Market-1501 plus AI City data: eye-level, close-up people. MEVA is high-mounted cameras and small, distant people.
3. **Out of the box, re-ID alone is not enough.** The best model puts the right person first about **55% of the time** among 1,754 tracklets on 11 cameras, and in the top 5 about two-thirds of the time. In Argus the candidates are first cut by camera layout and walking time, to the few people who just left an adjacent camera. The model then chooses among a handful, not 1,754. That gating is required, not optional.
4. **Speed is not a constraint.** Re-ID runs once per track, not per frame. Even on CPU, OSNet-AIN takes about 13 ms per crop. On the GPU it is a small Triton model next to RF-DETR.

## Caveats

- **NVIDIA preprocessing** follows TAO's ReID spec: RGB, ImageNet mean, std 0.226, 256×128. To make sure NVIDIA's low scores weren't our mistake, the ResNet-50 was rerun with other input formats. Standard rank-1:
  - documented RGB + TAO normalisation: **25.0** (the format used above, and the best);
  - BGR: 18.0;
  - 0–1 without normalisation: 6.6;
  - raw 0–255: 7.0.

  So the numbers above are NVIDIA's best on this footage.
- **Licences.**
  - OSNet code is MIT, but the OSNet-AIN weights are trained on MSMT17, which is licensed for research only. This is the same flag as for any public re-ID weights.
  - NVIDIA's models come under NVIDIA's Model EULA, which the user accepted for evaluation on 2026-10-23.
  - MEVID's own licence is not stated (`eval/reid_research.md`).
- **No fine-tuning.** Training on MEVID's train split would likely raise every score. It is not done here, because MEVID's licence is unconfirmed.
- Single run, 8 frames per tracklet. The model files and their SHA-256 sums are in `%LOCALAPPDATA%/terriwatch/models/reid/*/SHA256SUMS`.
