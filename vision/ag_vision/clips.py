"""A rolling buffer of each camera's own compressed video, so a short clip around an alarm can be cut later.

A real camera never stops, so nothing is recorded by default: the last AG_CLIP_BUFFER_S seconds of encoded
packets stay in memory (about 1 MB per second of a 2K camera at 8 Mbit/s) and fall off the back. The console
asks for a clip only once it knows the alarm needs review (triage), which can be 10-30 s after the alarm, so
the buffer must outlast that. Packets are kept exactly as the camera sent them: cutting a clip is a remux,
never a re-encode (no GPL encoder, nearly no CPU), and it starts on the keyframe at or before the asked start.

Timestamps are rewritten onto one continuous timeline, because a looped file restarts at zero each loop and
an RTSP reconnect starts a new stream: clip time is wall-clock seconds, not the source's own clock.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from fractions import Fraction

import av

log = logging.getLogger(__name__)
OUT_TB = Fraction(1, 90_000)


@dataclass(frozen=True)
class _Pkt:
    wall: float    # epoch seconds when the packet arrived (live) or was due (paced file)
    pts: float     # seconds on the buffer's continuous timeline
    dts: float
    key: bool
    data: bytes


class ClipBuffer:
    """Thread-safe: the camera thread adds packets, HTTP handlers cut clips."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self._q: deque[_Pkt] = deque()
        self._lock = threading.Lock()
        self._codec: tuple | None = None    # (codec name, width, height, extradata) of the current source
        self._template: bytes | None = None  # a one-frame MP4 carrying the source's codec settings, for muxing
        self._src: av.video.stream.VideoStream | None = None  # the open source, until the template is made
        self._tb: Fraction = OUT_TB
        self._base = 0.0                    # added to the source's own pts so the timeline never runs back
        self._src0: float | None = None     # the source's first dts, in seconds, since open()
        self._last = 0.0                    # newest dts on the timeline

    def open(self, stream: av.video.stream.VideoStream) -> None:
        """A new container (file loop or reconnect). Different codec settings start the buffer afresh."""
        cc = stream.codec_context
        codec = (cc.name, cc.width, cc.height, bytes(cc.extradata or b""))
        with self._lock:
            if codec != self._codec:
                self._q.clear()
                self._codec, self._template = codec, None
            self._src = stream
            self._tb = stream.time_base or OUT_TB
            self._base, self._src0 = self._last + 0.1, None  # a small gap where the source restarted

    def add(self, pkt: av.Packet, wall: float | None = None) -> None:
        """`wall`: when the packet is due (epoch seconds); default now, as it arrives from a live camera."""
        if pkt.dts is None or pkt.size == 0:
            return
        dts, pts = float(pkt.dts * self._tb), float((pkt.pts if pkt.pts is not None else pkt.dts) * self._tb)
        now = time.time() if wall is None else wall
        if self._template is None and self._src is not None and pkt.is_keyframe:
            self._template = _template(self._src, pkt)
            self._src = None
        with self._lock:
            if self._src0 is None:
                self._src0 = dts
            d, p = self._base + dts - self._src0, self._base + pts - self._src0
            self._last = max(self._last, d)
            self._q.append(_Pkt(now, p, d, bool(pkt.is_keyframe), bytes(pkt)))
            # Drop whole groups of pictures from the back, but keep a keyframe at or before (now - seconds)
            while len(self._q) > 1:
                nxt = next((i for i, q in enumerate(self._q) if i and q.key), None)
                if nxt is None or self._q[nxt].wall > now - self.seconds:
                    break
                for _ in range(nxt):
                    self._q.popleft()

    def span(self) -> tuple[float, float] | None:
        with self._lock:
            return (self._q[0].wall, self._q[-1].wall) if self._q else None

    def clip(self, start: float, end: float) -> bytes | None:
        """An MP4 of [start, end] (epoch seconds), from the keyframe at or before start; None if not held."""
        with self._lock:
            pkts, template = list(self._q), self._template
        if not pkts or template is None or pkts[0].wall > start:
            return None  # the start has already fallen off the buffer
        first = max((i for i, p in enumerate(pkts) if p.key and p.wall <= start), default=None)
        if first is None:
            return None
        sel = [p for p in pkts[first:] if p.wall <= end]
        buf = io.BytesIO()
        # A stream built by hand from the codec name and extradata muxes, but its packets don't decode: only
        # a stream copied from the source's own parameters does, hence the template.
        with av.open(io.BytesIO(template)) as tmpl, av.open(buf, "w", format="mp4") as out:
            s = out.add_stream_from_template(tmpl.streams.video[0])
            s.time_base = OUT_TB
            t0 = sel[0].dts
            for p in sel:
                pk = av.Packet(p.data)
                pk.dts, pk.pts = round((p.dts - t0) / OUT_TB), round((max(p.pts, p.dts) - t0) / OUT_TB)
                pk.is_keyframe, pk.time_base, pk.stream = p.key, OUT_TB, s
                out.mux(pk)
        return buf.getvalue()


def _template(stream: av.video.stream.VideoStream, key: av.Packet) -> bytes | None:
    """A one-frame MP4 with the stream's codec parameters, so clips can be muxed after the source has closed."""
    buf = io.BytesIO()
    try:
        with av.open(buf, "w", format="mp4") as out:
            s = out.add_stream_from_template(stream)
            pk = av.Packet(bytes(key))
            pk.pts = pk.dts = 0
            pk.is_keyframe, pk.time_base, pk.stream = True, stream.time_base, s
            out.mux(pk)
    except av.FFmpegError as e:
        log.warning("clip template: %s; no clips from this source", e)
        return None
    return buf.getvalue()
