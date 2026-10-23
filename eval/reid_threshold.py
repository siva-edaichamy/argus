"""Pick the handoff match rule for OSNet-AIN on MEVID: similarity threshold and margin over the runner-up.

    python eval/reid_threshold.py --mevid <dir as for reid_bakeoff.py> --model <osnet_ain/model.onnx> [--frames 8]

Uses the deployed model (uint8 crops in, unit fingerprints out) and the deployed fingerprint: the mean of
per-crop fingerprints, renormalised. Identity = (person, outfit), as in the handoff case. Two questions:

1. Pairs: how often do two cross-camera tracklets of the same person, and of different people, score
   above a threshold?
2. Gated handoff: after camera layout and walking time, the matcher sees a handful of candidates. For
   each query tracklet, draw candidate sets of size k from other cameras: either the true person plus
   k-1 others ("present"), or k others ("absent", the person went somewhere else). The rule links the
   best candidate when its score >= T and beats the runner-up by >= margin. Report correct links,
   wrong links and no-link for both cases.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image

from reid_bakeoff import extract, load_split, pick_frames


def embed(sess, files: list[Path], batch: int = 64) -> np.ndarray:
    out = []
    for i in range(0, len(files), batch):
        x = np.stack([np.asarray(Image.open(p).convert("RGB").resize((128, 256), Image.BILINEAR), np.uint8)
                      for p in files[i:i + batch]])
        out.append(sess.run(None, {"crops": x})[0])
    return np.concatenate(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mevid", type=Path, required=True)
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--trials", type=int, default=20)
    a = ap.parse_args()

    names, tracks, _ = load_split(a.mevid / "mevid-v1-annotation-data")
    picks = pick_frames(tracks, a.frames)
    files = sorted({names[i] for p in picks for i in p})
    chips = a.mevid / f"test-crops-{a.frames}"
    extract(a.mevid / "mevid-v1-bbox-test.tgz", set(files), chips)
    index = {n: i for i, n in enumerate(files)}

    so = ort.SessionOptions()
    so.intra_op_num_threads = 12
    f = embed(ort.InferenceSession(str(a.model), so, providers=["CPUExecutionProvider"]), [chips / n for n in files])
    tf = np.stack([f[[index[names[i]] for i in p]].mean(axis=0) for p in picks])
    tf /= np.linalg.norm(tf, axis=1, keepdims=True)

    ident = tracks[:, 2] * 1000 + tracks[:, 3]
    person, cam = tracks[:, 2], tracks[:, 4]
    sim = tf @ tf.T
    cross = cam[:, None] != cam[None, :]
    same = (ident[:, None] == ident[None, :]) & cross
    other_person = (person[:, None] != person[None, :]) & cross  # same person in other clothes: left out
    iu = np.triu_indices(len(tf), 1)
    s_same, s_diff = sim[iu][same[iu]], sim[iu][other_person[iu]]
    pairs = {f"{t:.2f}": {"same_above": round(100 * float((s_same >= t).mean()), 1),
                          "diff_above": round(100 * float((s_diff >= t).mean()), 2)}
             for t in np.arange(0.40, 0.86, 0.05)}
    print(json.dumps({"tracklets": len(tf), "same_pairs": int(len(s_same)), "diff_pairs": int(len(s_diff)),
                      "same_median": round(float(np.median(s_same)), 3),
                      "diff_median": round(float(np.median(s_diff)), 3),
                      "diff_p99": round(float(np.quantile(s_diff, 0.99)), 3), "pairs": pairs}), flush=True)

    rng = np.random.default_rng(42)
    queries = [q for q in range(len(tf)) if same[q].any()]
    for k in (3, 5, 10):
        for t in (0.50, 0.55, 0.60, 0.65, 0.70):
            for margin in (0.0, 0.05, 0.10):
                n = {"present": [0, 0, 0], "absent": [0, 0]}  # present: right, wrong, none; absent: wrong, none
                for q in queries:
                    trues = np.flatnonzero(same[q])
                    others = np.flatnonzero(other_person[q])
                    for _ in range(a.trials):
                        for case in ("present", "absent"):
                            if case == "present":
                                cand = np.r_[rng.choice(trues, 1), rng.choice(others, k - 1, replace=False)]
                            else:
                                cand = rng.choice(others, k, replace=False)
                            s = sim[q, cand]
                            o = np.argsort(-s)
                            ok = s[o[0]] >= t and (k == 1 or s[o[0]] - s[o[1]] >= margin)
                            if case == "present":
                                n[case][0 if ok and ident[cand[o[0]]] == ident[q] else 1 if ok else 2] += 1
                            else:
                                n[case][0 if ok else 1] += 1
                tot_p, tot_a = sum(n["present"]), sum(n["absent"])
                print(json.dumps({"k": k, "threshold": t, "margin": margin,
                                  "present": {"right": round(100 * n["present"][0] / tot_p, 1),
                                              "wrong": round(100 * n["present"][1] / tot_p, 1),
                                              "none": round(100 * n["present"][2] / tot_p, 1)},
                                  "absent": {"wrong": round(100 * n["absent"][0] / tot_a, 1),
                                             "none": round(100 * n["absent"][1] / tot_a, 1)}}), flush=True)


if __name__ == "__main__":
    main()
