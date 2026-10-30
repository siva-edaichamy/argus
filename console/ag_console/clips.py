"""Alarm clips: a short clip of each alarm that needs review, kept in the data lake (user request 2026-10-26).

Cameras stream all the time and nothing is recorded by default: ag-vision keeps only the last
AG_CLIP_BUFFER_S seconds of each camera in memory. This keeper cuts the alarm's own moment out of that
buffer, from AG_CLIP_PRE_S before the alarm to AG_CLIP_POST_S after it, and stores it only if the alarm
needs review, the same split as the Alarms pane:

- triage says Review or Urgent, or its look failed: store;
- triage says Routine: hold the clip in memory in case a later look raises the alarm (then store), and let
  it go when the alarm is cleared or after HOLD_S;
- not looked at yet: wait for the first look (about 10 s, minutes when triage is busy); an alarm still
  unlooked at UNDECIDED_S has sat in Needs review all that time, so store it;
- triage off (no language model): every alarm needs review, so every clip is stored.

The clip is fetched as soon as its window has passed, before triage decides, so the buffer never has to
outlast triage. Storing is one row into ag_bronze.clip_out, a PXF writable table: Greenplum writes it to HDFS
as Parquet, so this process needs no Hadoop client. The alarm then records `clip_stored` with the size and
SHA-256 (alarm_audit), never the video itself. Nothing here is on the alarm path.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime

import pg8000.native

from .db import pool

log = logging.getLogger(__name__)
PRE_S = float(os.environ.get("AG_CLIP_PRE_S", "5"))
POST_S = float(os.environ.get("AG_CLIP_POST_S", "15"))
HOLD_S = 600        # a Routine alarm's clip is held this long in case a later look raises it
# No triage decision by then: the alarm has sat in Needs review all along, so keep its clip. Triage looks at one
# alarm at a time, so after a restart or a busy minute a first look can take a while (60 s was too short:
# 2026-10-26, a clip was kept for an alarm triage then called Routine). Waiting costs only memory.
UNDECIDED_S = 300
CACHE = 8           # recently stored or played clips kept in memory, so replay doesn't rescan HDFS
MAX_HELD = 20       # clips waiting for a decision or for the lake; past this the oldest waiting one goes
STORE_TIMEOUT_S = 300  # one clip's upload; a site LAN takes a second, the dev VPN (0.4 MB/s) most of a minute


class ClipKeeper(threading.Thread):
    def __init__(self, book, vision_for: Callable[[str], str], triage_on: Callable[[], bool],
                 link_up: Callable[[], bool] = lambda: True):
        super().__init__(name="clips", daemon=True)
        self.book, self.vision_for, self.triage_on = book, vision_for, triage_on  # cam -> ag-vision base URL
        self.link_up = link_up  # a site's link to the hub: the lake is there, so uploads wait for it
        self._held: dict[str, dict] = {}    # alarm_id -> {"data", "start", "end", "at"}
        self._done: set[str] = set()        # stored, dropped or missed: never looked at again
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._pending: dict[str, bytes] = {}  # queued for the lake (or waiting for the link): playable meanwhile
        # Uploads run on their own thread: one can take a minute on a slow link, and cutting the next camera's
        # clip must not wait for it, or that clip's start leaves ag-vision's buffer.
        self._uploads: queue.Queue[tuple[dict, dict]] = queue.Queue()
        self._lock = threading.Lock()
        self.stored = self.dropped = self.missed = self.errors = 0
        self.last_error: str | None = None

    @property
    def on(self) -> bool:
        return pool.configured and self.is_alive()

    def run(self) -> None:
        try:
            ready = pool.rows("SELECT to_regclass('ag_bronze.clip_out') IS NOT NULL AS ok")[0]["ok"]
        except Exception as e:  # noqa: BLE001 (Greenplum down at start: clips stay off, alarms don't care)
            ready, self.last_error = False, str(e)[:300]
        if not ready:
            log.info("alarm clips off: no ag_bronze.clip_out (PXF not set up; see db/schema/006_clips.sql)")
            return
        threading.Thread(target=self._uploader, name="clips-upload", daemon=True).start()
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 (one bad alarm or a lake outage must not stop the keeper)
                log.warning("clips: %s", e)
            time.sleep(2)

    def tick(self) -> None:
        now = time.time()
        alarms = {a["alarm_id"]: a for a in self.book.snapshot()["alarms"]}
        self._done &= alarms.keys()  # forget alarms the book no longer keeps
        for aid in list(self._held):
            if aid not in alarms:
                self._drop(aid, "alarm gone")
        for aid, a in alarms.items():
            if aid in self._done:
                continue
            if a.get("clip"):  # stored before a restart (restored alarm)
                self._done.add(aid)
                continue
            raised =datetime.fromisoformat(a["raised_at"]).timestamp()
            if aid not in self._held:
                if now < raised + POST_S:
                    continue  # the clip's window has not passed yet
                if now > raised + HOLD_S:
                    self._done.add(aid)  # from before this process started, or long past: not ours to cut
                    continue
                if (data := self._fetch(a["cam_id"], raised - PRE_S, raised + POST_S)) is None:
                    self._done.add(aid)
                    continue
                self._held[aid] = {"data": data, "start": raised - PRE_S, "end": raised + POST_S, "at": now}
                if len(self._held) > MAX_HELD:
                    self._drop(min(self._held, key=lambda k: self._held[k]["at"]), "too many waiting")
            keep = self._needs_review(a, now - raised)
            if keep:
                self._done.add(aid)
                h = self._held.pop(aid)
                with self._lock:
                    self._pending[aid] = h["data"]
                self._uploads.put((a, h))
            elif keep is False and (a["state"] == "CLEARED" or now - raised > HOLD_S):
                self._drop(aid, "routine")

    def _needs_review(self, a: dict, age_s: float) -> bool | None:
        """True: store. False: Routine for now. None: not looked at yet."""
        if not self.triage_on():
            return True
        t = a.get("triage") or {}
        if t.get("status") == "error":
            return True
        if t.get("status") == "done" and t.get("priority"):
            return t["priority"] != "Routine"
        return True if age_s > UNDECIDED_S else None

    def _fetch(self, cam: str, start: float, end: float) -> bytes | None:
        url = f"{self.vision_for(cam)}/cams/{cam}/clip.mp4?start={start:.3f}&end={end:.3f}"
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            self.missed += 1
            log.info("clip %s %.0f-%.0f not available: %s %s", cam, start, end, e.code, e.reason)
        except OSError as e:
            self.missed += 1
            log.warning("clip %s: ag-vision unreachable: %s", cam, e)
        return None

    def _uploader(self) -> None:
        while True:
            item = self._uploads.get()
            while not self.link_up():  # held in memory until the link returns; the cut is already done
                time.sleep(2)
            self._store(*item)
            aid = item[0]["alarm_id"]
            with self._lock:  # stored: the cache keeps it for replay; not stored: keep it playable here a while
                data = self._pending.pop(aid, None)
            if data is not None and aid not in self._cache:
                self._remember(aid, data)

    @property
    def uploading(self) -> int:
        return self._uploads.qsize()

    def _store(self, a: dict, h: dict) -> None:
        aid, data = a["alarm_id"], h["data"]
        sha, stored_at = hashlib.sha256(data).hexdigest(), datetime.now(UTC)
        t = a.get("triage") or {}
        try:
            # Its own connection, with a timeout sized for video rather than the pool's 30 s for queries. The
            # video goes as base64 text: pg8000 sends a bytes parameter about 6x slower than text of the same
            # size (measured 2026-10-26: 3 MB took 50 s as bytes, 8 s as text, over the dev VPN).
            c = pg8000.native.Connection(**pool.params, timeout=STORE_TIMEOUT_S, application_name="ag-clips")
            try:
                c.run("INSERT INTO ag_bronze.clip_out VALUES (:alarm_id, :incident_id, :cam_id, :cam_name, "
                      ":priority, :raised_at, :clip_start, :clip_end, 'video/mp4', :bytes, :sha256, :stored_at, "
                      "decode(:video, 'base64'))",
                      alarm_id=aid, incident_id=a.get("incident_id") or aid, cam_id=a["cam_id"],
                      cam_name=a["cam_name"], priority=t.get("priority") if t.get("status") == "done" else None,
                      raised_at=datetime.fromisoformat(a["raised_at"]),
                      clip_start=datetime.fromtimestamp(h["start"], UTC), clip_end=datetime.fromtimestamp(h["end"], UTC),
                      bytes=len(data), sha256=sha, stored_at=stored_at, video=base64.b64encode(data).decode())
            finally:
                c.close()
        except Exception as e:  # noqa: BLE001 (any lake failure is counted, never raised)
            # Not retried: an HDFS that refuses one clip (permissions, space) refuses the next one too, and the
            # buffer has moved on. The alarm itself is untouched; the miss is counted and shown in How it works.
            self.errors += 1
            self.last_error = str(e)[:300]
            log.warning("clip %s not stored: %s", aid, self.last_error)
            return
        self.stored += 1
        self._remember(aid, data)
        self.book.set_clip(aid, {"bytes": len(data), "sha256": sha, "stored_at": stored_at.isoformat(),
                                 "start": datetime.fromtimestamp(h["start"], UTC).isoformat(),
                                 "seconds": round(h["end"] - h["start"])})
        log.info("clip %s stored: %.1f MB", aid, len(data) / 1e6)

    def _drop(self, aid: str, why: str) -> None:
        self._held.pop(aid, None)
        self._done.add(aid)
        self.dropped += 1
        log.debug("clip %s dropped: %s", aid, why)

    def _remember(self, aid: str, data: bytes) -> None:
        with self._lock:
            self._cache[aid] = data
            self._cache.move_to_end(aid)
            while len(self._cache) > CACHE:
                self._cache.popitem(last=False)

    def local(self, aid: str) -> bytes | None:
        """The clip if this site still holds it: cut and waiting for a decision, queued for the lake, or recent."""
        with self._lock:
            data = self._pending.get(aid) or self._cache.get(aid)
        if data is None and (h := self._held.get(aid)) is not None:
            data = h["data"]
        return data

    def local_ids(self) -> list[str]:
        with self._lock:
            return [*self._pending, *self._cache, *list(self._held)]

    def video(self, aid: str) -> bytes | None:
        """A stored clip: from memory if recent, else read back from HDFS through PXF."""
        with self._lock:
            if (data := self._cache.get(aid)) is not None:
                return data
        rows = pool.rows("SELECT encode(video, 'base64') AS v FROM ag_bronze.clip WHERE alarm_id = :aid", aid=aid)
        if not rows:
            return None
        data = base64.b64decode(rows[0]["v"])
        self._remember(aid, data)
        return data
