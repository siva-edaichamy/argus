"""Creates (or updates) the user-provided service ag-greenplum from the repo .env, for the space targeted.

    python deploy/cf/create_ups.py

The apps connect as GP_USER (tw_app), never the owner. Credentials go straight from .env to `cf`; nothing is
printed or written. Stdlib only. The `greenplum` tag is what ag_console.db looks for in VCAP_SERVICES.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NAME = "ag-greenplum"


def dotenv(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def main() -> int:
    env = dotenv(REPO / ".env")
    missing = [k for k in ("GP_HOST", "GP_USER", "GP_PASSWORD") if not env.get(k)]
    if missing:
        print(f"missing in .env: {', '.join(missing)}", file=sys.stderr)
        return 1
    creds = json.dumps({"host": env["GP_HOST"], "port": int(env.get("GP_PORT") or 5432),
                        "database": env.get("GP_DATABASE") or "terriwatch",
                        "user": env["GP_USER"], "password": env["GP_PASSWORD"]})
    cf = shutil.which("cf") or "cf"
    exists = subprocess.run([cf, "service", NAME], check=False, capture_output=True).returncode == 0
    verb = "update-user-provided-service" if exists else "create-user-provided-service"
    r = subprocess.run([cf, verb, NAME, "-p", creds, "-t", "greenplum"], check=False,
                       capture_output=True, text=True)
    print(f"{NAME}: {'updated' if exists else 'created'}" if r.returncode == 0 else r.stdout + r.stderr)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
