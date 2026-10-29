"""ag-cams: the MEVA loops as RTSP cameras on the platform, so ag-vision reads cameras exactly as on site.

    python cams.py          # in the ag-cams bundle (deploy/cf/push.py builds it)

Runs MediaMTX (MIT) and publishes every footage/loops/<cam>.mp4 to rtsp://127.0.0.1:8554/<cam>, all from one
instant, so the cam6/cam7 pair stays in step. ag-vision reads rtsp://ag-cams.apps.internal:8554/<cam>
(cameras.yaml); only apps with a network policy to port 8554 can reach it. Packets are copied, never
re-encoded. If MediaMTX or any loop stops, the process exits and the platform restarts it, so the loops
always restart together.
"""

from __future__ import annotations

import logging
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from rtsp_publish import publish

HERE = Path(__file__).resolve().parent
LOOPS = HERE / "footage" / "loops"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("ag-cams")


def wait_for_port(port: int, timeout_s: float = 30) -> None:
    import socket
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    sys.exit(f"MediaMTX did not open {port}")


def main() -> None:
    binary = HERE / ("mediamtx.exe" if os.name == "nt" else "mediamtx")  # .exe: a local test on Windows
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)  # a push from Windows may not keep the bit
    server = subprocess.Popen([str(binary), str(HERE / "mediamtx.yml")])
    wait_for_port(8554)
    loops = sorted(LOOPS.glob("*.mp4"))
    if not loops:
        sys.exit(f"no loops in {LOOPS}")
    failed = threading.Event()
    t0 = time.monotonic() + 1.0  # every loop's first frame is due at the same instant

    def run(src: Path) -> None:
        try:
            publish(str(src), f"rtsp://127.0.0.1:8554/{src.stem}", t0)
        except Exception as e:
            log.error("%s stopped: %s", src.stem, e)
        failed.set()

    for src in loops:
        threading.Thread(target=run, args=(src,), name=src.stem, daemon=True).start()
    log.info("publishing %s", ", ".join(p.stem for p in loops))
    while not failed.is_set() and server.poll() is None:
        failed.wait(1)
    server.terminate()
    sys.exit("a camera loop or MediaMTX stopped; exiting so the platform restarts them together")


if __name__ == "__main__":
    os.chdir(HERE)
    main()
