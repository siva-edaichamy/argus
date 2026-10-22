"""Export RF-DETR (Apache-2.0 sizes only) to ONNX for Triton's ONNX Runtime backend.

Dev-time tool; run on a machine with internet once, then ship the ONNX + checksum offline.
    uv run --no-project --with "rfdetr[onnx]" python inference/tools/export_rfdetr.py --size medium --out <dir>
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
from pathlib import Path

APACHE_SIZES = {"nano": "RFDETRNano", "small": "RFDETRSmall", "medium": "RFDETRMedium", "large": "RFDETRLarge"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", choices=APACHE_SIZES, default="medium")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    import rfdetr

    model = getattr(rfdetr, APACHE_SIZES[args.size])()
    res = model.model.resolution
    work = args.out / "_export"
    model.export(output_dir=str(work))
    onnx = next(work.rglob("*.onnx"))
    dest = args.out / "model.onnx"
    shutil.move(onnx, dest)
    shutil.rmtree(work, ignore_errors=True)
    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    (args.out / "model.onnx.sha256").write_text(f"{sha}  model.onnx\n")
    print(f"rf-detr-{args.size} resolution={res} -> {dest} sha256={sha}")


if __name__ == "__main__":
    main()
