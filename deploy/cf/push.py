"""Builds each Argus app's bundle and pushes it to the targeted space (deploy/cf/manifest.yml).

    python deploy/cf/push.py                         # all four apps
    python deploy/cf/push.py ag-console              # just one (or several)
    python deploy/cf/push.py --build-only            # bundles only, no cf calls
    python deploy/cf/push.py --triton 10.0.0.5:8001  # set TRITON_URL on the vision apps and restart them

Bundles live in %LOCALAPPDATA%\\argus\\cf\\<app>, outside OneDrive and git: the code, requirements.txt exported
from uv.lock with its wheels in vendor/ (the foundation has no internet), runtime.txt, and for the vision apps their cameras' MEVA loops (eval/fetch_meva.py). The footage
is pushed to the site's own platform; it never goes in git. cf push skips files the platform already holds, so
only the first push uploads the video. Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "deploy" / "cf" / "manifest.yml"
LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "argus"
FOOTAGE = Path(os.environ.get("AG_FOOTAGE_DIR") or LOCAL / "footage")
PY = "3.12"
RUNTIME = f"python-{PY}.*"
PLATFORMS = ["manylinux_2_35_x86_64", "manylinux_2_34_x86_64", "manylinux_2_28_x86_64", "manylinux_2_17_x86_64",
             "manylinux2014_x86_64", "linux_x86_64"]  # cflinuxfs4 is Ubuntu 22.04, glibc 2.35

VISION = {"ag-vision": ["cam1", "cam2", "cam3", "cam4", "cam5"], "ag-vision-handoff": ["cam6", "cam7"]}
CONSOLE = ["ag-console", "ag-devsink"]
ROUND_MB = 300  # new video per upload; see rounds()
APPS = [*VISION, *CONSOLE]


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


def requirements(project: Path, dst: Path) -> None:
    """requirements.txt from uv.lock, and every wheel in vendor/: the foundation has no internet, so the
    buildpack installs offline from vendor/ (pip --no-index). Linux wheels for the buildpack's Python."""
    r = subprocess.run(["uv", "export", "--project", str(project), "--frozen", "--no-hashes", "--no-dev",
                        "--no-emit-project", "--no-header"], capture_output=True, text=True, check=True)
    (dst / "requirements.txt").write_text(r.stdout, encoding="utf-8")
    platforms = [a for tag in PLATFORMS for a in ("--platform", tag)]
    subprocess.run(["uvx", "pip", "download", "-q", "-r", str(dst / "requirements.txt"), "-d", str(dst / "vendor"),
                    "--only-binary=:all:", "--python-version", PY, "--implementation", "cp", *platforms],
                   check=True)


def build(app: str, cams: list[str] | None = None) -> Path:
    """`cams`: a vision app's loops to include (default all of them)."""
    dst = LOCAL / "cf" / app
    # code is rebuilt every time; footage is kept, so it is only linked once
    for p in dst.glob("*"):
        if p.name != "footage":
            remove(p)
    dst.mkdir(parents=True, exist_ok=True)
    if app in VISION:
        copytree(REPO / "vision" / "ag_vision", dst / "ag_vision")
        shutil.copy2(REPO / "vision" / "cameras.yaml", dst / "cameras.yaml")
        requirements(REPO / "vision", dst)
        loops = dst / "footage" / "loops"
        loops.mkdir(parents=True, exist_ok=True)
        cams = VISION[app] if cams is None else cams
        for cam in cams:
            src = FOOTAGE / "loops" / f"{cam}.mp4"
            if not src.exists():
                sys.exit(f"{src} is missing: run eval/fetch_meva.py first")
            link_or_copy(src, loops / src.name)
        for stale in loops.glob("*.mp4"):
            if stale.stem not in cams:
                stale.unlink()
    else:
        copytree(REPO / "console" / "ag_console", dst / "ag_console")
        copytree(REPO / "console" / "ui", dst / "ui")
        requirements(REPO / "console", dst)
    (dst / "runtime.txt").write_text(RUNTIME + "\n", encoding="utf-8")
    print(f"built {dst}", flush=True)
    return dst


def rounds(app: str) -> list[list[str]]:
    """Growing sets of a vision app's loops, each adding at most ROUND_MB of new video. The foundation's load
    balancer cuts an upload off after about 500 MB (a 609 MB push died at 82%, 2026-10-29), but the platform
    keeps every file it has received, so each round uploads only the loops the earlier rounds did not."""
    out, cams, new = [], [], 0
    for cam in VISION[app]:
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
    ap.add_argument("--triton", metavar="HOST:PORT", help="set TRITON_URL (gRPC) on the vision apps")
    a = ap.parse_args()
    if unknown := set(a.apps) - set(APPS):
        ap.error(f"unknown app: {', '.join(sorted(unknown))}")
    apps = a.apps or (APPS if not a.triton else [])
    cf = shutil.which("cf") or "cf"

    for app in apps:
        if a.build_only:
            build(app)
            continue
        steps = rounds(app) if app in VISION else [None]
        for i, cams in enumerate(steps):
            last = i == len(steps) - 1
            run(cf, "push", app, "-f", str(MANIFEST), "-p", str(build(app, cams)), *([] if last else ["--no-start"]))
    if a.build_only:
        return 0
    if any(app in VISION or app == "ag-console" for app in apps):
        for v in VISION:  # c2c: the console asks each vision app for frames and clips on apps.internal
            run(cf, "add-network-policy", "ag-console", v, "--port", "8080", "--protocol", "tcp", check=False)
    if a.triton:
        for v in VISION:
            run(cf, "set-env", v, "TRITON_URL", a.triton)
            run(cf, "restart", v)
    return 0


if __name__ == "__main__":
    sys.exit(main())
