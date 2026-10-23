"""Re-ID bake-off on MEVID: which appearance model links the same person across MEVA cameras best?

    python eval/reid_bakeoff.py --mevid <dir with mevid-v1-annotation-data/ and mevid-v1-bbox-test.tgz>
                                --models <dir with ONNX models> [--frames 8]

Standard video re-ID scoring on MEVID's test split (Davila et al., WACV 2023): each tracklet is K evenly
spaced crops, embedded and averaged into one L2-normalised vector; queries (query_IDX.txt) are ranked
against every other tracklet by cosine similarity, ignoring gallery tracklets of the same identity on the
same camera, so every hit is a cross-camera match. Two identity definitions:

- standard:    a person is a person, even in different clothes (MEVID's protocol; clothes-changing);
- same outfit: (person, outfit) is the identity and the same person in other clothes is left out.
               That is the Argus handoff case: one person, minutes apart, same clothes.

Every model sees 256x128 RGB crops. Results go to stdout as JSON lines. Research tool: the models and the
MEVID crops stay in %LOCALAPPDATA%, outside the repo.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import tarfile
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image

# Each model's preprocessing. OSNet (torchreid) uses ImageNet mean/std; NVIDIA TAO ReID uses ImageNet mean
# with std 0.226 (its experiment spec).
IMAGENET = ([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])
TAO = ([0.485, 0.456, 0.406], [0.226, 0.226, 0.226])
MODELS = {
    "OSNet x1.0 (Market-1501)": ("osnet/osnet_x1_0_market1501.onnx", IMAGENET),
    "OSNet-AIN x1.0 (MSMT17)": ("osnet/osnet_ain_x1_0_msmt17.onnx", IMAGENET),
    "NVIDIA ReID ResNet-50": ("nvidia/resnet50_market1501_aicity156.onnx", TAO),
    "NVIDIA ReID Swin-Tiny": ("nvidia/swin_tiny_market1501_aicity156_featuredim256.onnx", TAO),
    "NVIDIA ReID Swin-Base": ("nvidia/swin_base_market1501_aicity156_featuredim256.onnx", TAO),
}


def load_split(ann: Path):
    names = [ln.strip() for ln in open(ann / "test_name.txt") if ln.strip()]
    tracks = np.loadtxt(ann / "track_test_info.txt").astype(int)  # start, end, person, outfit, camera
    query = np.loadtxt(ann / "query_IDX.txt").astype(int).ravel()
    return names, tracks, query


def pick_frames(tracks: np.ndarray, k: int) -> list[list[int]]:
    return [sorted({int(round(i)) for i in np.linspace(s, e, k)}) for s, e, *_ in tracks]


def extract(tgz: Path, wanted: set[str], out: Path) -> None:
    """One pass over the archive, keeping only the crops the evaluation uses."""
    out.mkdir(parents=True, exist_ok=True)
    have = {p.name for p in out.iterdir()}
    if wanted <= have:
        return
    with tarfile.open(tgz, "r|gz") as tar:
        for m in tar:
            base = os.path.basename(m.name)
            if m.isfile() and base in wanted and base not in have:
                (out / base).write_bytes(tar.extractfile(m).read())


def crops(paths: list[Path], mean, std) -> np.ndarray:
    a = np.stack([np.asarray(Image.open(p).convert("RGB").resize((128, 256), Image.BILINEAR), np.float32) / 255
                  for p in paths])
    return ((a - mean) / std).transpose(0, 3, 1, 2).astype(np.float32)


def embed(sess: ort.InferenceSession, files: list[Path], norm, batch: int = 64) -> tuple[np.ndarray, float]:
    mean, std = (np.array(v, np.float32) for v in norm)
    name, feats, t = sess.get_inputs()[0].name, [], 0.0
    for i in range(0, len(files), batch):
        x = crops(files[i:i + batch], mean, std)
        t0 = time.perf_counter()
        feats.append(sess.run(None, {name: x})[0])
        t += time.perf_counter() - t0
    return np.concatenate(feats), 1000 * t / len(files)


def evaluate(f: np.ndarray, ids: np.ndarray, cams: np.ndarray, query: np.ndarray,
             ignore: np.ndarray | None = None) -> dict:
    """CMC rank-1/5 and mAP. `ignore[q, g]` True = neither a hit nor a miss for that query."""
    f = f / np.linalg.norm(f, axis=1, keepdims=True)
    gallery = np.setdiff1d(np.arange(len(f)), query)
    sim = f[query] @ f[gallery].T
    r1 = r5 = 0
    aps = []
    for qi, q in enumerate(query):
        keep = ~((ids[gallery] == ids[q]) & (cams[gallery] == cams[q]))  # same identity, same camera: skip
        if ignore is not None:
            keep &= ~ignore[q, gallery]
        g, s = gallery[keep], sim[qi, keep]
        order = np.argsort(-s)
        hits = ids[g[order]] == ids[q]
        if not hits.any():
            continue
        first = int(np.argmax(hits))
        r1 += first == 0
        r5 += first < 5
        pos = np.flatnonzero(hits)
        aps.append(np.mean((np.arange(len(pos)) + 1) / (pos + 1)))
    n = len(aps)
    return {"queries": n, "rank1": round(100 * r1 / n, 1), "rank5": round(100 * r5 / n, 1),
            "mAP": round(100 * float(np.mean(aps)), 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mevid", type=Path, required=True)
    ap.add_argument("--models", type=Path, required=True)
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--only", nargs="*", help="model names to run (default: all)")
    a = ap.parse_args()

    names, tracks, query = load_split(a.mevid / "mevid-v1-annotation-data")
    picks = pick_frames(tracks, a.frames)
    files = sorted({names[i] for p in picks for i in p})
    chips = a.mevid / f"test-crops-{a.frames}"
    extract(a.mevid / "mevid-v1-bbox-test.tgz", set(files), chips)
    index = {n: i for i, n in enumerate(files)}
    person, outfit, cam = tracks[:, 2], tracks[:, 3], tracks[:, 4]
    outfit_id = person * 1000 + outfit
    other_clothes = (person[:, None] == person[None, :]) & (outfit_id[:, None] != outfit_id[None, :])
    print(json.dumps({"tracklets": len(tracks), "queries": len(query), "crops": len(files),
                      "people": int(len(set(person))), "cameras": int(len(set(cam)))}), flush=True)

    so = ort.SessionOptions()
    so.intra_op_num_threads = 12
    for label, (rel, norm) in MODELS.items():
        if a.only and label not in a.only:
            continue
        sess = ort.InferenceSession(str(a.models / rel), so, providers=["CPUExecutionProvider"])
        f, ms = embed(sess, [chips / n for n in files], norm)
        tf = np.stack([f[[index[names[i]] for i in p]].mean(axis=0) for p in picks])
        print(json.dumps({"model": label, "dim": int(f.shape[1]), "cpu_ms_per_crop": round(ms, 2),
                          "standard": evaluate(tf, person, cam, query),
                          "same_outfit": evaluate(tf, outfit_id, cam, query, other_clothes)}), flush=True)


if __name__ == "__main__":
    main()
