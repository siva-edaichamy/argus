"""Camera-scaling load test: how many cameras one GPU and N CPU cores carry (dev workstation).

    python eval/load/run_load.py --cams 10 25 50 --fps 5 10 [--clip d1|2k] [--scale 1024] [--per-proc 5]

Spreads the simulated cameras over processes of --per-proc cameras each (as CF spreads them over
instances), samples GPU and Triton while they run, and appends one JSON line per scenario to
%LOCALAPPDATA%/terriwatch/loadtest/results.jsonl. Stop the live tw-vision first, or it shares the GPU.
A camera "keeps up" when it delivers at least 90% of its target frame rate.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "terriwatch"
CLIPS = {
    "d1": [str(BASE / "footage" / "loops" / f"cam{i}.mp4") for i in range(1, 6)],  # 704x480, 15 fps
    "2k": [str(BASE / "footage" / "loadtest" / "cam2k.mp4")],                       # 2560x1440, 15 fps
}


def triton_metrics(url: str) -> dict[str, float]:
    text = urllib.request.urlopen(url, timeout=5).read().decode()
    out = {}
    for k in ("inference_count", "inference_queue_duration_us", "inference_compute_infer_duration_us",
              "inference_compute_input_duration_us"):
        m = re.search(rf'^nv_{k}{{model="rfdetr"[^}}]*}} (\S+)', text, re.M)
        out[k] = float(m.group(1)) if m else 0.0
    return out


def gpu_sampler(stop: threading.Event, out: list) -> None:
    p = subprocess.Popen(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits",
                          "-lms", "1000"], stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        if stop.is_set():
            break
        u, m = (float(x) for x in line.split(","))
        out.append((u, m))
    p.kill()


def triton_cpu() -> float | None:
    """CPU cores used by the Triton container (inside WSL)."""
    try:
        r = subprocess.run(["wsl.exe", "-d", "Ubuntu", "--", "docker", "stats", "--no-stream", "--format",
                            "{{.CPUPerc}}", "tw-triton"], capture_output=True, text=True, timeout=30)
        return round(float(r.stdout.strip().rstrip("%")) / 100, 2)
    except Exception:
        return None


def scenario(n: int, fps: float, clip: str, scale: int, per_proc: int, warmup: float, window: float,
             metrics_url: str, prefilter: bool = False) -> dict:
    procs = []
    for first in range(0, n, per_proc):
        k = min(per_proc, n - first)
        cmd = [sys.executable, str(HERE / "simcams.py"), "--cams", str(k), "--first", str(first), "--fps", str(fps),
               "--warmup", str(warmup), "--window", str(window), "--clips", *CLIPS[clip]]
        if scale:
            cmd += ["--scale", str(scale)]
        if prefilter:
            cmd += ["--prefilter"]
        procs.append(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True))
    time.sleep(warmup + 2)
    stop, gpu = threading.Event(), []
    threading.Thread(target=gpu_sampler, args=(stop, gpu), daemon=True).start()
    m0, t0 = triton_metrics(metrics_url), time.monotonic()
    time.sleep(window / 2)
    tcpu = triton_cpu()
    time.sleep(max(1, window / 2 - 6))
    m1, dt = triton_metrics(metrics_url), time.monotonic() - t0
    stop.set()
    parts = []
    for p in procs:
        out, _ = p.communicate(timeout=120)
        lines = [ln for ln in out.splitlines() if ln.startswith("{")]
        if lines:
            parts.append(json.loads(lines[-1]))
    fps_all = [f for p in parts for f in p["fps_per_cam"]]
    calls = m1["inference_count"] - m0["inference_count"]
    per = lambda k: round((m1[k] - m0[k]) / calls / 1000, 2) if calls else None
    lat95 = [p["det_p95"] for p in parts if p["det_p95"] is not None]
    return {
        "cams": n, "fps_target": fps, "clip": clip, "scale": scale or None, "per_proc": per_proc, "prefilter": prefilter,
        "skipped_pct": round(statistics.mean(p["skipped_pct"] for p in parts), 1) if prefilter and parts else None,
        "size": parts[0]["size"] if parts else None, "reported": len(fps_all),
        "fps_mean": round(statistics.mean(fps_all), 2) if fps_all else 0,
        "fps_min": round(min(fps_all), 2) if fps_all else 0,
        "keeping_up_pct": round(100 * sum(f >= 0.9 * fps for f in fps_all) / n, 1),
        "app_cpu_cores": round(sum(p["cpu_cores"] for p in parts), 2),
        "triton_cpu_cores": tcpu,
        "infer_per_s": round(calls / dt, 1),
        "triton_queue_ms": per("inference_queue_duration_us"), "triton_compute_ms": per("inference_compute_infer_duration_us"),
        "triton_input_ms": per("inference_compute_input_duration_us"),
        "det_p50_ms": round(statistics.median([p["det_p50"] for p in parts if p["det_p50"]]), 1) if parts else None,
        "det_p95_ms": round(max(lat95), 1) if lat95 else None,
        "det_errors": sum(p["det_errors"] for p in parts),
        "gpu_util_mean": round(statistics.mean(u for u, _ in gpu), 1) if gpu else None,
        "gpu_util_max": max((u for u, _ in gpu), default=None),
        "gpu_mem_mb": max((m for _, m in gpu), default=None),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cams", type=int, nargs="+", required=True)
    ap.add_argument("--fps", type=float, nargs="+", default=[10])
    ap.add_argument("--clip", choices=CLIPS, default="d1")
    ap.add_argument("--scale", type=int, default=0)
    ap.add_argument("--per-proc", type=int, default=5)
    ap.add_argument("--warmup", type=float, default=20)
    ap.add_argument("--window", type=float, default=40)
    ap.add_argument("--metrics", default="http://127.0.0.1:8002/metrics")
    ap.add_argument("--label", default="")
    ap.add_argument("--prefilter", action="store_true", help="CPU motion prefilter on in every simulated camera")
    a = ap.parse_args()
    out = BASE / "loadtest" / "results.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    for fps in a.fps:
        for n in a.cams:
            r = scenario(n, fps, a.clip, a.scale, a.per_proc, a.warmup, a.window, a.metrics, a.prefilter)
            r["label"] = a.label
            with out.open("a") as f:
                f.write(json.dumps(r) + "\n")
            print(json.dumps(r), flush=True)
            time.sleep(5)  # let the GPU drain between scenarios


if __name__ == "__main__":
    main()
