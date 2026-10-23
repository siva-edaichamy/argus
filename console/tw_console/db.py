"""Greenplum access for the console (pg8000, BSD-3: psycopg2 is LGPL). A tiny pool; connections are not shared.

Env: GP_HOST, GP_PORT, GP_DATABASE, GP_USER, GP_PASSWORD (the tw_app role), or a bound user-provided
service tagged `greenplum` on CF.
"""

from __future__ import annotations

import json
import logging
import os
import queue
from collections.abc import Iterator
from contextlib import contextmanager

import pg8000.native

log = logging.getLogger(__name__)


def _params() -> dict | None:
    for svcs in json.loads(os.environ.get("VCAP_SERVICES", "{}")).values():
        for svc in svcs:
            if "greenplum" in svc.get("tags", []):
                c = svc["credentials"]
                return {"host": c["host"], "port": int(c.get("port", 5432)), "database": c["database"],
                        "user": c["user"], "password": c["password"]}
    if not os.environ.get("GP_HOST"):
        return None
    return {"host": os.environ["GP_HOST"], "port": int(os.environ.get("GP_PORT", "5432")),
            "database": os.environ.get("GP_DATABASE", "terriwatch"),
            "user": os.environ["GP_USER"], "password": os.environ["GP_PASSWORD"]}


class Pool:
    def __init__(self, size: int = 8):
        self._p: dict | None = None
        self._idle: queue.LifoQueue[pg8000.native.Connection] = queue.LifoQueue(maxsize=size)

    @property
    def params(self) -> dict | None:  # read lazily: .env may be loaded after this module is imported
        if self._p is None:
            self._p = _params()
        return self._p

    @property
    def configured(self) -> bool:
        return self.params is not None

    @contextmanager
    def conn(self) -> Iterator[pg8000.native.Connection]:
        if not self.params:
            raise RuntimeError("Greenplum is not configured (GP_* in .env)")
        try:
            c = self._idle.get_nowait()
        except queue.Empty:
            c = pg8000.native.Connection(**self.params, timeout=30, application_name="tw-console")
            c.run("SET TIME ZONE 'UTC'")  # the browser formats local time
        ok = False
        try:
            yield c
            ok = True
        finally:
            if ok:
                try:
                    self._idle.put_nowait(c)
                except queue.Full:
                    c.close()
            else:
                try:
                    c.close()
                except Exception:
                    pass

    @contextmanager
    def tx(self) -> Iterator[pg8000.native.Connection]:
        """One transaction: a change and its audit row land together or not at all."""
        with self.conn() as c:
            c.run("START TRANSACTION")
            try:
                yield c
            except BaseException:
                c.run("ROLLBACK")
                raise
            c.run("COMMIT")

    def rows(self, sql: str, **params) -> list[dict]:
        with self.conn() as c:
            data = c.run(sql, **params)
            cols = [d["name"] for d in c.columns or []]
            return [dict(zip(cols, r)) for r in data]


pool = Pool()
