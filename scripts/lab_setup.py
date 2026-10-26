"""Set up and run Argus in a lab: one GPU machine, a Greenplum 7 database, a RabbitMQ broker.

    python scripts/lab_setup.py all       # every setup step in order; safe to re-run
    python scripts/lab_setup.py start     # run ag-vision, the devsink and ag-console; Ctrl+C stops them
    python scripts/lab_setup.py check     # what is missing or unreachable

Steps, each idempotent and runnable alone: env, rabbit, venvs, footage, models, triton, db, check, start.
The guide is docs/lab-setup.md. Standard library only, Python 3.11+, Linux or Windows (Triton then runs
in WSL Ubuntu). Venvs, footage, weights and logs go under ARGUS_HOME, outside the repo:
%LOCALAPPDATA%/argus on Windows, ~/.cache/argus elsewhere. Secrets go only into the gitignored .env.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENV_FILE = REPO / ".env"
WINDOWS = os.name == "nt"
HOME = Path(os.environ["LOCALAPPDATA"], "argus") if WINDOWS and os.environ.get("LOCALAPPDATA") \
    else Path.home() / ".cache" / "argus"
VENVS, MODELS, LOGS = HOME / "venvs", HOME / "models", HOME / "logs"
WSL_DISTRO = os.environ.get("AG_WSL_DISTRO", "Ubuntu")
RABBIT_IMAGE = "rabbitmq:4.2-management"  # MPL-2.0; lab only, a site with a broker uses its own


def say(msg: str) -> None:
    print(f"\n== {msg}", flush=True)


def run(cmd: list[str], cwd: Path = REPO, env: dict | None = None, check: bool = True) -> int:
    print("  $ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})}, check=check).returncode


def read_env() -> dict[str, str]:
    """The repo .env as a dict (enough of dotenv's syntax for this file: KEY=value, quotes, # comments)."""
    out: dict[str, str] = {}
    if not ENV_FILE.exists():
        return out
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v[:1] in "'\"" and v[-1:] == v[:1] and len(v) > 1:
            v = v[1:-1]
        else:
            v = "" if v.startswith("#") else v.split(" #", 1)[0].strip()
        out[k.strip()] = v
    return out


def venv_python(name: str) -> Path:
    return VENVS / name / ("Scripts/python.exe" if WINDOWS else "bin/python")


def reachable(host: str, port: int, timeout: float = 3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_local(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1", "")


def triton_host_port(env: dict) -> tuple[str, int]:
    host, _, port = env.get("TRITON_URL", "127.0.0.1:8001").rpartition(":")
    return host or "127.0.0.1", int(port or 8001)


def docker() -> list[str] | None:
    """How to call Docker here: on PATH, or (Windows) inside WSL, where run_triton.sh puts Triton."""
    if shutil.which("docker"):
        return ["docker"]
    if WINDOWS and shutil.which("wsl"):
        return ["wsl", "-d", WSL_DISTRO, "--", "docker"]
    return None


# ---------------------------------------------------------------- env

def _ask(prompt: str, default: str = "", secret: bool = False) -> str:
    shown = f" [{default}]" if default and not secret else ""
    v = (getpass.getpass if secret else input)(f"  {prompt}{shown}: ").strip()
    return v or default


def _quote(v: str) -> str:
    return f"'{v}'" if any(c in v for c in " #'\"") else v


def step_env(_: argparse.Namespace) -> None:
    say("env: the site's settings in .env")
    if ENV_FILE.exists():
        print(f"  {ENV_FILE} exists; left as is. Edit it by hand, or delete it to be asked again.")
        return
    print("  Press Enter to take the value in brackets. Passwords are not echoed; they go only into .env.")
    vals = {
        "GP_HOST": _ask("Greenplum host"),
        "GP_PORT": _ask("Greenplum port", "5432"),
        "GP_OWNER_PASSWORD": _ask("Password to give tw_owner (owns the Argus schemas)", secret=True),
        "GP_PASSWORD": _ask("Password to give tw_app (the apps' login)", secret=True),
    }
    print("  RabbitMQ: give a broker's AMQP URI, or press Enter to run one in Docker on this machine.")
    uri = _ask("RabbitMQ URI (amqp://user:pass@host:5672/vhost)")
    if not uri:
        pw = _ask("Password for the local broker's user 'argus'", secret=True) or "argus"
        uri = f"amqp://argus:{urllib.parse.quote(pw, safe='')}@127.0.0.1:5672/%2F"
    vals["AG_RABBIT_URI"] = uri
    vals["TRITON_URL"] = _ask("Triton gRPC address (host:port)", "127.0.0.1:8001")
    llm = _ask("Language model, OpenAI-compatible base URL (Enter = none: Ask, briefing and triage off)")
    vals["AG_LLM_BASE_URL"] = llm
    if llm:
        vals["AG_LLM_MODEL"] = _ask("Model name", "gemma4:26b")
    vals["AG_SITE_TZ"] = _ask("Site time zone (IANA)", "America/New_York")
    has_reid = (MODELS / "osnet_ain" / "model.onnx").exists()
    vals["AG_REID"] = "on" if has_reid else "off"  # following across cameras needs the OSNet-AIN model

    lines, done = [], set()
    for line in (REPO / ".env.example").read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in vals:
            lines.append(f"{key}={_quote(vals[key])}")
            done.add(key)
        else:
            lines.append(line)
    lines += [f"{k}={_quote(v)}" for k, v in vals.items() if k not in done]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  wrote {ENV_FILE} (gitignored). Following across cameras: {vals['AG_REID']}.")


# ---------------------------------------------------------------- rabbit

def step_rabbit(_: argparse.Namespace) -> None:
    say("rabbit: a local RabbitMQ broker, only if .env points at this machine")
    u = urllib.parse.urlparse(read_env().get("AG_RABBIT_URI", ""))
    if not u.hostname or not is_local(u.hostname):
        print(f"  broker is {u.hostname or '(not set)'}; nothing to run here")
        return
    if reachable("127.0.0.1", u.port or 5672):
        print("  a broker already answers on this machine")
        return
    d = docker() or sys.exit("  Docker not found: install it, or point AG_RABBIT_URI at an existing broker")
    if run([*d, "start", "ag-rabbit"], check=False) != 0:
        # streams are a core queue type over AMQP 0-9-1, so no plugin is needed; ports stay on this machine
        run([*d, "run", "-d", "--name", "ag-rabbit", "--restart", "unless-stopped",
             "-p", "127.0.0.1:5672:5672", "-p", "127.0.0.1:15672:15672",
             "-e", f"RABBITMQ_DEFAULT_USER={urllib.parse.unquote(u.username or 'argus')}",
             "-e", f"RABBITMQ_DEFAULT_PASS={urllib.parse.unquote(u.password or 'argus')}", RABBIT_IMAGE])
    for _ in range(60):
        if reachable("127.0.0.1", u.port or 5672):
            print("  broker up (management UI: http://127.0.0.1:15672)")
            return
        time.sleep(2)
    sys.exit("  broker did not come up; see: docker logs ag-rabbit")


# ---------------------------------------------------------------- venvs, footage, models

def step_venvs(_: argparse.Namespace) -> None:
    say(f"venvs: Python environments for ag-vision and ag-console in {VENVS}")
    shutil.which("uv") or sys.exit("  uv not found: https://docs.astral.sh/uv/ (pip install uv works too)")
    for app in ("vision", "console"):
        run(["uv", "sync", "--frozen"], cwd=REPO / app, env={"UV_PROJECT_ENVIRONMENT": str(VENVS / app)})


def step_footage(_: argparse.Namespace) -> None:
    say("footage: the seven MEVA camera loops (CC-BY-4.0, Kitware and IARPA)")
    loops = Path(os.environ.get("AG_FOOTAGE_DIR") or HOME / "footage") / "loops"
    if len(list(loops.glob("cam*.mp4"))) >= 7:
        print(f"  have {loops}")
        return
    run(["uv", "run", "--no-project", "--with", "av", "--with", "pyyaml", "python", "eval/fetch_meva.py"])


def step_models(_: argparse.Namespace) -> None:
    say(f"models: RF-DETR Medium (Apache-2.0) for Triton, in {MODELS}")
    dest = MODELS / "rfdetr" / "model.onnx"
    if dest.exists():
        print(f"  have {dest}")
    else:
        work = MODELS / "_export"
        run(["uv", "run", "--no-project", "--with", "rfdetr[onnx]", "python", "inference/tools/export_rfdetr.py",
             "--size", "medium", "--out", str(work)])
        dest.parent.mkdir(parents=True, exist_ok=True)
        run(["uv", "run", "--no-project", "--with", "onnx", "python", "inference/tools/add_preprocess.py",
             str(work / "model.onnx"), str(dest)])
        shutil.rmtree(work, ignore_errors=True)
    if not (MODELS / "osnet_ain" / "model.onnx").exists():
        print("  no OSNet-AIN model: following across cameras stays off (AG_REID=off). See docs/lab-setup.md.")


# ---------------------------------------------------------------- triton

def _wsl_path(p: Path) -> str:
    drive, rest = p.drive.rstrip(":").lower(), p.as_posix()[len(p.drive):]
    return f"/mnt/{drive}{rest}"


def step_triton(_: argparse.Namespace) -> None:
    say("triton: NVIDIA Triton with the models, on this machine's GPU")
    host, port = triton_host_port(read_env())
    if not is_local(host):
        print(f"  Triton is {host}:{port}: copy {MODELS} there and run deploy/local/run_triton.sh on it")
        return
    script = REPO / "deploy" / "local" / "run_triton.sh"
    if WINDOWS:
        run(["wsl", "-d", WSL_DISTRO, "--", "env", f"AG_MODELS_DIR={_wsl_path(MODELS)}", "bash", _wsl_path(script)])
    else:
        run(["bash", str(script)], env={"AG_MODELS_DIR": str(MODELS)})
    print("  waiting for Triton; the first start builds TensorRT engines and can take several minutes")
    keep = _wsl_keepalive()
    try:
        for _ in range(180):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8000/v2/models/rfdetr/ready", timeout=3) as r:
                    if r.status == 200:
                        print("  rfdetr ready")
                        return
            except OSError:
                pass
            time.sleep(5)
        sys.exit("  rfdetr not ready after 15 minutes; see: docker logs ag-triton")
    finally:
        if keep:
            keep.terminate()


def _wsl_keepalive() -> subprocess.Popen | None:
    """WSL stops its VM, and Triton with it, when no session is open (Windows only)."""
    if WINDOWS and is_local(triton_host_port(read_env())[0]):
        return subprocess.Popen(["wsl", "-d", WSL_DISTRO, "--", "sleep", "infinity"])
    return None


# ---------------------------------------------------------------- db

def step_db(_: argparse.Namespace) -> None:
    say("db: the terriwatch database, roles and schemas, then the Argus tables and views")
    pg = ["uv", "run", "--no-project", "--with", "psycopg2-binary", "--with", "python-dotenv", "python"]
    print("  bootstrap needs a Greenplum superuser once (GP_ADMIN_USER, default gpadmin); it never DROPs")
    run([*pg, "db/bootstrap.py"])
    run([*pg, "db/apply.py"])


# ---------------------------------------------------------------- check

def step_check(_: argparse.Namespace) -> bool:
    say("check")
    env, ok = read_env(), True

    def line(state: str, what: str, hint: str = "") -> None:
        nonlocal ok
        ok &= state != "MISSING"
        print(f"  {state:8} {what}" + (f"  ({hint})" if hint and state != "ok" else ""))

    line("ok" if sys.version_info >= (3, 11) else "MISSING", f"Python {sys.version.split()[0]}", "3.11+")
    line("ok" if shutil.which("uv") else "MISSING", "uv")
    line("ok" if ENV_FILE.exists() else "MISSING", ".env", "step: env")
    for app in ("vision", "console"):
        line("ok" if venv_python(app).exists() else "MISSING", f"venv {app}", "step: venvs")
    loops = Path(env.get("AG_FOOTAGE_DIR") or HOME / "footage") / "loops"
    line("ok" if len(list(loops.glob("cam*.mp4"))) >= 7 else "MISSING", f"footage {loops}", "step: footage")
    line("ok" if (MODELS / "rfdetr" / "model.onnx").exists() else "MISSING", "RF-DETR model", "step: models")
    reid = (MODELS / "osnet_ain" / "model.onnx").exists()
    line("ok" if reid else "optional", "OSNet-AIN model (following across cameras)",
         "" if reid else "AG_REID=off without it")
    if env.get("GP_HOST"):
        line("ok" if reachable(env["GP_HOST"], int(env.get("GP_PORT", 5432))) else "MISSING",
             f"Greenplum {env['GP_HOST']}:{env.get('GP_PORT', 5432)}")
    else:
        line("MISSING", "Greenplum", "GP_HOST in .env")
    u = urllib.parse.urlparse(env.get("AG_RABBIT_URI", ""))
    line("ok" if u.hostname and reachable(u.hostname, u.port or 5672) else "MISSING",
         f"RabbitMQ {u.hostname}:{u.port or 5672}", "step: rabbit")
    host, port = triton_host_port(env)
    line("ok" if reachable(host, port) else "MISSING", f"Triton gRPC {host}:{port}", "step: triton")
    llm = env.get("AG_LLM_BASE_URL", "")
    if llm and "your-" not in llm:
        lu = urllib.parse.urlparse(llm)
        line("ok" if reachable(lu.hostname or "", lu.port or 80) else "MISSING", f"language model {llm}")
    else:
        line("optional", "language model", "Ask, the shift briefing and triage are off without it")
    print("\n  ready: python scripts/lab_setup.py start" if ok else "\n  fix the MISSING lines, then run check again")
    return ok


# ---------------------------------------------------------------- start

def _wait_http(url: str, seconds: int) -> bool:
    for _ in range(seconds):
        try:
            with urllib.request.urlopen(url, timeout=2):
                return True
        except OSError:
            time.sleep(1)
    return False


def step_start(args: argparse.Namespace) -> None:
    say("start: ag-vision :8090, devsink, ag-console :8095")
    for app in ("vision", "console"):
        venv_python(app).exists() or sys.exit("  venvs missing: python scripts/lab_setup.py venvs")
    LOGS.mkdir(parents=True, exist_ok=True)
    bind = args.host
    procs: list[subprocess.Popen] = []
    if keep := _wsl_keepalive():
        procs.append(keep)

    def spawn(name: str, app: str, cmd: list[str]) -> None:
        log = open(LOGS / f"{name}.log", "ab")  # noqa: SIM115 (kept open for the child's lifetime)
        procs.append(subprocess.Popen([str(venv_python(app)), *cmd], cwd=REPO / app, stdout=log,
                                      stderr=subprocess.STDOUT))
        print(f"  {name} started; log {LOGS / f'{name}.log'}")

    try:
        spawn("ag-vision", "vision", ["-m", "uvicorn", "ag_vision.app:app", "--host", "127.0.0.1", "--port", "8090"])
        _wait_http("http://127.0.0.1:8090/health", 120) or print("  ag-vision is slow to answer; see its log")
        spawn("devsink", "console", ["-m", "ag_console.devsink"])
        spawn("ag-console", "console", ["-m", "uvicorn", "ag_console.app:app", "--host", bind, "--port", "8095"])
        _wait_http("http://127.0.0.1:8095/", 60) or print("  ag-console is slow to answer; see its log")
        where = "127.0.0.1" if bind == "127.0.0.1" else socket.gethostname()
        print(f"\n  Argus console: http://{where}:8095   (Ctrl+C stops everything)")
        while all(p.poll() is None for p in procs):
            time.sleep(2)
        print("  a process exited; stopping the rest (see the logs)")
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        print("  stopped")


# ---------------------------------------------------------------- main

STEPS = {"env": step_env, "rabbit": step_rabbit, "venvs": step_venvs, "footage": step_footage,
         "models": step_models, "triton": step_triton, "db": step_db, "check": step_check, "start": step_start}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["all", *STEPS])
    ap.add_argument("--host", default="127.0.0.1",
                    help="start: address ag-console listens on (0.0.0.0 to let other lab machines view it)")
    args = ap.parse_args()
    os.chdir(REPO)
    if args.step == "all":
        for name in ("env", "rabbit", "venvs", "footage", "models", "triton", "db", "check"):
            STEPS[name](args)
    else:
        STEPS[args.step](args)


if __name__ == "__main__":
    main()
