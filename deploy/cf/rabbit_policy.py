"""Caps the size of Argus's event streams on ag-rabbit with a policy (idempotent).

    python deploy/cf/rabbit_policy.py            # apply, then show the queues
    python deploy/cf/rabbit_policy.py --show     # just show

Why: each zone event carries a JPEG crop, and the streams kept 7 days (x-max-age). On 2026-10-29 they held
552k messages, the broker raised a resource alarm and blocked every publisher; ag-vision's publishes hung
with no error and no alarm was raised. A queue's arguments can't change after it is declared, but a policy
can add `max-length-bytes` (the broker uses the smaller of argument and policy). Greenplum keeps the record
(devsink), so the streams only need enough history to replay a restart. `ag.config` is not capped: ag-vision
reads its last message.

Uses the service key `tw-rabbit-dev` on ag-rabbit (tags management, policymaker), read with `cf`, never printed.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request

SERVICE, KEY, NAME = "ag-rabbit", "tw-rabbit-dev", "ag-stream-retention"
POLICY = {
    "pattern": r"^ag\.(zone-events|tracks|alarm-events|handoffs)$",
    "apply-to": "queues",
    "priority": 10,
    # Retention is checked when a segment fills, so segments are kept small enough for the cap to bite.
    "definition": {"max-length-bytes": 2 * 1024**3, "stream-max-segment-size-bytes": 100 * 1024**2},
}


def credentials() -> dict:
    out = subprocess.run([shutil.which("cf") or "cf", "service-key", SERVICE, KEY], capture_output=True,
                         text=True, check=True).stdout
    c = json.loads(out[out.index("{"):])
    return c.get("credentials", c)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()
    c = credentials()
    u = urllib.parse.urlparse(c["http_api_uri"])
    base = f"{u.scheme}://{u.hostname}/api/"
    auth = base64.b64encode(f"{urllib.parse.unquote(u.username)}:{urllib.parse.unquote(u.password)}".encode())
    # the management route on *.sys is signed by the foundation's own CA, which this workstation doesn't hold
    ctx = ssl._create_unverified_context()
    vhost = urllib.parse.quote(c["vhost"], safe="")

    def call(method: str, path: str, body: dict | None = None):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": "Basic " + auth.decode(),
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            return json.loads(r.read() or b"null")

    if not a.show:
        call("PUT", f"policies/{vhost}/{NAME}", POLICY)
        print(f"policy {NAME} applied")
    for q in call("GET", f"queues/{vhost}"):
        print(f"{q['name']:18} {q.get('type'):8} messages={q.get('messages')} policy={q.get('effective_policy_definition') or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
