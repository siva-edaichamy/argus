"""Runs the demo's real sites (site/sites.toml) on this workstation, each as a facility would run it.

    python site/run_site.py rabbit                 # the site broker: RabbitMQ in WSL Docker, one vhost per site
    python site/run_site.py start [north depot]    # ag-vision, ag-console and ag-uplink per site (Ctrl+C stops)
    python site/run_site.py reset [north depot]    # before a demo: clear open alarms, restore a cut link
    python site/run_site.py hub                    # the operations centre locally (ag-hub :8099, ag-hub-ingest,
                                                   # simulated sites); normally it runs on Tanzu Platform instead

A site keeps its events on its own broker (AG_SITE_RABBIT_URI in .env, created here on first run), and ag-uplink
forwards them to the hub's broker (AG_RABBIT_URI in .env). Triton and the language model are the same as for
the single deployment. Never run the hub here while ag-hub-ingest runs on the platform: both would write.
Logs go to %LOCALAPPDATA%\\argus\\logs\\site-<site>-<app>.log. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from lab_setup import ENV_FILE, LOGS, WSL_DISTRO, reachable, read_env, venv_python  # noqa: E402

SITES = tomllib.loads((Path(__file__).with_name("sites.toml")).read_text(encoding="utf-8"))["sites"]
RABBIT_IMAGE = "rabbitmq:4.2-management"  # MPL-2.0 (docs/provenance.md)
CONTAINER = "ag-site-rabbit"
AMQP_PORT, MGMT_PORT = 5673, 15673  # beside a lab broker on 5672, if there is one


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Errors show docker's own message, never the command: it carries the broker password. `wsl --exec` runs
    docker without a shell, which would expand the ".*" permission patterns as globs."""
    cmd = ["wsl", "-d", WSL_DISTRO, "--exec", "docker", *args] if os.name == "nt" else ["docker", *args]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        sys.exit(f"  docker {args[0]} failed: {r.stderr.strip()[-400:]}")
    return r


def site_uri() -> str:
    """The site broker's URI without a vhost. Made once, with a random password, and kept in .env (gitignored)."""
    env = read_env()
    if uri := env.get("AG_SITE_RABBIT_URI"):
        return uri
    uri = f"amqp://argus-site:{secrets.token_urlsafe(18)}@127.0.0.1:{AMQP_PORT}"
    with ENV_FILE.open("a", encoding="utf-8") as f:
        f.write(f"\n# the demo's site broker (site/run_site.py), one vhost per site\nAG_SITE_RABBIT_URI={uri}\n")
    print("  AG_SITE_RABBIT_URI added to .env")
    return uri


def step_rabbit() -> None:
    u = urllib.parse.urlparse(site_uri())
    if docker("start", CONTAINER, check=False).returncode != 0:
        docker("run", "-d", "--name", CONTAINER, "--restart", "unless-stopped",
               "-p", f"127.0.0.1:{AMQP_PORT}:5672", "-p", f"127.0.0.1:{MGMT_PORT}:15672",
               "-e", f"RABBITMQ_DEFAULT_USER={u.username}", "-e", f"RABBITMQ_DEFAULT_PASS={u.password}", RABBIT_IMAGE)
    for _ in range(60):
        if docker("exec", CONTAINER, "rabbitmq-diagnostics", "-q", "check_running", check=False).returncode == 0:
            break
        time.sleep(2)
    else:
        sys.exit(f"  site broker did not come up: wsl docker logs {CONTAINER}")
    for site in SITES:  # one vhost per site: on the real thing, each site has its own broker.
        docker("exec", CONTAINER, "rabbitmqctl", "add_vhost", site, check=False)
        docker("exec", CONTAINER, "rabbitmqctl", "set_permissions", "-p", site, u.username, ".*", ".*", ".*")
    print(f"  site broker up: 127.0.0.1:{AMQP_PORT}, vhosts {', '.join(SITES)} "
          f"(management http://127.0.0.1:{MGMT_PORT})")


def version() -> str:
    r = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=REPO, capture_output=True, text=True)
    return r.stdout.strip() or "dev"


def wait_http(url: str, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            urllib.request.urlopen(url, timeout=3).close()
            return True
        except OSError:
            time.sleep(2)
    return False


class Procs:
    def __init__(self):
        self.procs: list[tuple[str, subprocess.Popen]] = []

    def spawn(self, name: str, app: str, args: list[str], env: dict[str, str]) -> None:
        LOGS.mkdir(parents=True, exist_ok=True)
        log = open(LOGS / f"{name}.log", "ab")  # noqa: SIM115 (kept open for the child's lifetime)
        p = subprocess.Popen([str(venv_python(app)), *args], cwd=REPO / app, env={**os.environ, **env},
                             stdout=log, stderr=subprocess.STDOUT)
        self.procs.append((name, p))
        print(f"  {name} started; log {LOGS / f'{name}.log'}", flush=True)

    def wait(self) -> None:
        try:
            while True:
                for name, p in self.procs:
                    if p.poll() is not None:
                        print(f"  {name} exited ({p.returncode}); stopping the rest (see its log)")
                        return
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            for _, p in self.procs:
                if p.poll() is None:
                    p.terminate()
            for _, p in self.procs:
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
            print("  stopped")


def step_start(names: list[str]) -> None:
    env = read_env()
    hub = env.get("AG_RABBIT_URI") or sys.exit("  AG_RABBIT_URI (the hub's broker) is not set in .env")
    base = site_uri()
    if not reachable("127.0.0.1", AMQP_PORT):
        sys.exit("  the site broker is not running: python site/run_site.py rabbit")
    ver, procs = version(), Procs()
    for name in names:
        s = SITES.get(name) or sys.exit(f"  unknown site {name}: {', '.join(SITES)}")
        common = {"AG_SITE_ID": name, "AG_SITE_NAME": s["name"], "AG_SITE_REGION": s.get("region", ""),
                  "AG_RABBIT_URI": f"{base}/{name}", "AG_VERSION": ver}
        vision = f"http://127.0.0.1:{s['vision_port']}"
        procs.spawn(f"site-{name}-vision", "vision",
                    ["-m", "uvicorn", "ag_vision.app:app", "--host", "127.0.0.1", "--port", str(s["vision_port"])],
                    common | {"AG_CAMERAS": ",".join(s["cameras"])})
        procs.spawn(f"site-{name}-uplink", "console", ["-m", "ag_console.uplink"],
                    common | {"AG_HUB_RABBIT_URI": hub, "AG_VISION_URL": vision,
                              "AG_UPLINK_PORT": str(s["uplink_port"]),
                              "AG_SITE_CONSOLE_URL": f"http://127.0.0.1:{s['console_port']}"})
    for name in names:
        s = SITES[name]
        vision = f"http://127.0.0.1:{s['vision_port']}"
        wait_http(vision + "/health", 180) or print(f"  {name}: ag-vision is slow to answer; see its log")
        procs.spawn(f"site-{name}-console", "console",
                    ["-m", "uvicorn", "ag_console.app:app", "--host", "127.0.0.1", "--port", str(s["console_port"])],
                    {"AG_SITE_ID": name, "AG_SITE_NAME": s["name"], "AG_RABBIT_URI": f"{base}/{name}",
                     "AG_VISION_URL": vision, "AG_UPLINK_URL": f"http://127.0.0.1:{s['uplink_port']}"})
    for name in names:
        print(f"  {SITES[name]['name']}: http://127.0.0.1:{SITES[name]['console_port']}")
    print("  Ctrl+C stops every site", flush=True)
    procs.wait()


def step_reset(names: list[str]) -> None:
    """Asks each running site console to reset (POST /api/demo/reset); the console does the work and records it."""
    for name in names:
        s = SITES.get(name) or sys.exit(f"  unknown site {name}: {', '.join(SITES)}")
        req = urllib.request.Request(f"http://127.0.0.1:{s['console_port']}/api/demo/reset", data=b"", method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                out = json.load(r)
        except OSError as e:
            print(f"  {s['name']}: console not answering ({e})")
            continue
        print(f"  {s['name']}: {len(out['cleared'])} open alarms cleared"
              + ("; link restored" if out.get("link_restored") else ""))


def step_hub() -> None:
    procs = Procs()
    procs.spawn("hub-ingest", "console", ["-m", "ag_console.hubingest"], {})
    procs.spawn("hub-sitesim", "console", ["-m", "ag_console.sitesim"], {})
    procs.spawn("hub", "console", ["-m", "uvicorn", "ag_console.hub:app", "--host", "127.0.0.1", "--port", "8099"], {})
    print(f"  operations centre: http://{socket.gethostname()}:8099 (bound to 127.0.0.1)", flush=True)
    procs.wait()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["rabbit", "start", "reset", "hub"])
    ap.add_argument("sites", nargs="*", help=" ".join(SITES))
    a = ap.parse_args()
    if a.step == "rabbit":
        step_rabbit()
    elif a.step == "start":
        step_start(a.sites or list(SITES))
    elif a.step == "reset":
        step_reset(a.sites or list(SITES))
    else:
        step_hub()


if __name__ == "__main__":
    main()
