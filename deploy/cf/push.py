"""Builds each Argus app's bundle and pushes it to the targeted space (deploy/cf/manifest.yml).

    python deploy/cf/push.py                         # every app (the single deployment and the hub)
    python deploy/cf/push.py ag-hub ag-hub-ingest ag-site-sim   # the operations centre only
    python deploy/cf/push.py ag-console              # just one (or several)
    python deploy/cf/push.py --build-only            # bundles only, no cf calls
    python deploy/cf/push.py --triton 10.0.0.5:8001  # set TRITON_URL on ag-vision and restart it

Bundles live in %LOCALAPPDATA%\\argus\\cf\\<app>, outside OneDrive and git: the code, requirements.txt exported
from uv.lock with its wheels in vendor/ (the foundation has no internet) and runtime.txt. ag-cams also carries
the MEVA loops (eval/fetch_meva.py) and the Linux MediaMTX build (MediaMTX in docs/provenance.md, unpacked to
%LOCALAPPDATA%\\argus\\tools\\mediamtx-linux). The footage goes to the site's own platform, never into git.
Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "deploy" / "cf" / "manifest.yml"
LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "argus"
FOOTAGE = Path(os.environ.get("AG_FOOTAGE_DIR") or LOCAL / "footage")
MEDIAMTX = LOCAL / "tools" / "mediamtx-linux"
PY = "3.12"
RUNTIME = f"python-{PY}.*"
PLATFORMS = ["manylinux_2_35_x86_64", "manylinux_2_34_x86_64", "manylinux_2_28_x86_64", "manylinux_2_17_x86_64",
             "manylinux2014_x86_64", "linux_x86_64"]  # cflinuxfs4 is Ubuntu 22.04, glibc 2.35

APPS = ["ag-cams", "ag-vision", "ag-console", "ag-devsink", "ag-hub", "ag-hub-ingest", "ag-site-sim"]
ROUND_MB = 300  # new video per upload; see rounds()
POLICIES = [("ag-console", "ag-vision", "8080"),  # frames, clips and /cams
            ("ag-vision", "ag-cams", "8554")]     # RTSP


def run(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=check)


def copytree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)


def link_or_copy(src: Path, dst: Path) -> None:
    """Hard link where possible (same volume): the loops are 100-240 MB each."""
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        return
    dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def remove(p: Path) -> None:
    """copytree keeps OneDrive's read-only folder attribute, which Windows then refuses to delete: clear it."""
    def writable(func, path, _exc) -> None:
        os.chmod(path, stat.S_IWRITE)
        func(path)

    shutil.rmtree(p, onexc=writable) if p.is_dir() else p.unlink()


def export(project: Path) -> str:
    return subprocess.run(["uv", "export", "--project", str(project), "--frozen", "--no-hashes", "--no-dev",
                           "--no-emit-project", "--no-header"], capture_output=True, text=True, check=True).stdout


def requirements(text: str, dst: Path) -> None:
    """requirements.txt, and every wheel in vendor/: the foundation has no internet, so the buildpack installs
    offline from vendor/ (pip --no-index). Linux wheels for the buildpack's Python."""
    (dst / "requirements.txt").write_text(text, encoding="utf-8")
    platforms = [a for tag in PLATFORMS for a in ("--platform", tag)]
    subprocess.run(["uvx", "pip", "download", "-q", "-r", str(dst / "requirements.txt"), "-d", str(dst / "vendor"),
                    "--only-binary=:all:", "--python-version", PY, "--implementation", "cp", *platforms],
                   check=True)


def loop_cams() -> list[str]:
    """The cameras that play a MEVA loop, in cameras.yaml order (read without a YAML parser: stdlib only)."""
    return re.findall(r"^\s*file:\s*loops/(\w+)\.mp4", (REPO / "vision" / "cameras.yaml").read_text(), re.M)


def build(app: str, cams: list[str] | None = None) -> Path:
    """`cams`: the loops ag-cams carries (default all of them)."""
    dst = LOCAL / "cf" / app
    # code is rebuilt every time; ag-cams' footage is kept, so each loop is linked once
    for p in dst.glob("*"):
        if not (app == "ag-cams" and p.name == "footage"):
            remove(p)
    dst.mkdir(parents=True, exist_ok=True)
    if app == "ag-cams":
        for f in ("cams.py", "mediamtx.yml"):
            shutil.copy2(REPO / "deploy" / "cf" / "ag_cams" / f, dst / f)
        shutil.copy2(REPO / "deploy" / "local" / "rtsp_publish.py", dst / "rtsp_publish.py")
        if not (MEDIAMTX / "mediamtx").exists():
            sys.exit(f"{MEDIAMTX / 'mediamtx'} is missing: unpack the linux_amd64 release (docs/provenance.md)")
        shutil.copy2(MEDIAMTX / "mediamtx", dst / "mediamtx")
        shutil.copy2(MEDIAMTX / "LICENSE", dst / "MEDIAMTX-LICENSE")
        # PyAV only, at the version ag-vision is locked to
        requirements("".join(line + "\n" for line in export(REPO / "vision").splitlines()
                             if line.startswith("av==")), dst)
        loops = dst / "footage" / "loops"
        loops.mkdir(parents=True, exist_ok=True)
        cams = loop_cams() if cams is None else cams
        for cam in cams:
            src = FOOTAGE / "loops" / f"{cam}.mp4"
            if not src.exists():
                sys.exit(f"{src} is missing: run eval/fetch_meva.py first")
            link_or_copy(src, loops / src.name)
        for stale in loops.glob("*.mp4"):
            if stale.stem not in cams:
                stale.unlink()
    elif app == "ag-vision":
        copytree(REPO / "vision" / "ag_vision", dst / "ag_vision")
        shutil.copy2(REPO / "vision" / "cameras.yaml", dst / "cameras.yaml")
        requirements(export(REPO / "vision"), dst)
    else:
        copytree(REPO / "console" / "ag_console", dst / "ag_console")
        copytree(REPO / "console" / "ui", dst / "ui")
        requirements(export(REPO / "console"), dst)
    (dst / "runtime.txt").write_text(RUNTIME + "\n", encoding="utf-8")
    print(f"built {dst}", flush=True)
    return dst


def rounds() -> list[list[str]]:
    """Growing sets of ag-cams' loops, each adding at most ROUND_MB of new video. The foundation's load
    balancer cuts an upload off after about 500 MB (a 609 MB push died at 82%, 2026-10-29), but the platform
    keeps every file it has received, so each round uploads only the loops the earlier rounds did not."""
    out, cams, new = [], [], 0
    for cam in loop_cams():
        size = (FOOTAGE / "loops" / f"{cam}.mp4").stat().st_size >> 20
        if cams and new + size > ROUND_MB:
            out.append(list(cams))
            new = 0
        cams.append(cam)
        new += size
    return [*out, cams]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("apps", nargs="*", metavar="APP", help=" | ".join(APPS))
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--triton", metavar="HOST:PORT", help="set TRITON_URL (gRPC) on ag-vision")
    a = ap.parse_args()
    if unknown := set(a.apps) - set(APPS):
        ap.error(f"unknown app: {', '.join(sorted(unknown))}")
    apps = a.apps or (APPS if not a.triton else [])
    cf = shutil.which("cf") or "cf"

    for app in apps:
        if a.build_only:
            build(app)
            continue
        for cams in rounds() if app == "ag-cams" else [None]:
            run(cf, "push", app, "-f", str(MANIFEST), "-p", str(build(app, cams)), "--no-start")
    if a.build_only:
        return 0
    # Policies before any app starts: ag-vision's health check waits for its camera on ag-cams, and an app
    # can't be named in a policy until it exists (the first push of 2026-10-29 timed out on exactly this).
    for src, dst, port in POLICIES:  # c2c on apps.internal; idempotent
        if src in apps or dst in apps:
            run(cf, "add-network-policy", src, dst, "--port", port, "--protocol", "tcp", check=False)
    for app in apps:  # in APPS order: the cameras, then vision, then what reads it
        run(cf, "restart", app)
    if a.triton:
        run(cf, "set-env", "ag-vision", "TRITON_URL", a.triton)
        run(cf, "restart", "ag-vision", "--strategy", "rolling")
    return 0


if __name__ == "__main__":
    sys.exit(main())
