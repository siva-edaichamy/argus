"""Loop a video file into an RTSP server in real time: a stand-in camera (dev test, and ag-cams on CF).

    python deploy/local/rtsp_publish.py <file.mp4> rtsp://user:pass@127.0.0.1:8554/cam8

RTSP test, end to end (run 2026-10-23, then as cam6: live at 10 fps; 401 on a wrong password; stale within
4 s of the stream stopping while the other cameras ran on; back by itself 18 s after it returned):
  1. MediaMTX v1.21.1 (MIT) from github.com/bluenviron/mediamtx/releases, windows_amd64.zip,
     sha256 faa97974861eb75a68b5aa326c78e7e7a6f670b5ef191bace78e715130381f23, unpacked to
     %LOCALAPPDATA%/argus/tools/mediamtx. Copy deploy/local/mediamtx-test.yml there, set its
     password, put the matching CAM8_RTSP_URL in .env, run `mediamtx.exe mediamtx-test.yml`.
  2. Run this script with a MEVA loop and $CAM8_RTSP_URL.
  3. Uncomment cam8 in vision/cameras.yaml and restart ag-vision. Stop this script to simulate an outage.

Copies the H.264 packets as they are (no re-encode, no GPL encoder) and rewrites timestamps on each
loop so the stream never restarts. Exits non-zero if the server goes away, like a camera dropping.
"""

from __future__ import annotations

import re
import sys
import time

import av


def publish(src: str, url: str, t0: float | None = None) -> None:
    """`t0` (time.monotonic()) is the instant the loop's first frame is due: loops cut to the same seconds
    and given the same t0 stay in step, like cam6 and cam7."""
    out = av.open(url, "w", format="rtsp", options={"rtsp_transport": "tcp"})
    with av.open(src) as probe:
        vin = probe.streams.video[0]
        vout = out.add_stream_from_template(vin)
        tb = vin.time_base
    print(f"publishing {src} -> {re.sub(r'//[^/@]+@', '//***@', url)}", flush=True)
    offset, t0, loop = 0, time.monotonic() if t0 is None else t0, 0
    try:
        while True:
            last = 0
            with av.open(src) as inp:
                for pkt in inp.demux(inp.streams.video[0]):
                    if pkt.dts is None:
                        continue
                    pkt.pts, pkt.dts = pkt.pts + offset, pkt.dts + offset
                    last = max(last, pkt.pts + (pkt.duration or 0))
                    due = float(pkt.dts * tb)
                    if (lag := due - (time.monotonic() - t0)) > 0:
                        time.sleep(lag)  # real time, like a camera
                    pkt.stream = vout
                    out.mux(pkt)
            offset, loop = last, loop + 1
            print(f"loop {loop} done", flush=True)
    finally:
        out.close()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    publish(sys.argv[1], sys.argv[2])
