"""Apply db/schema/*.sql in order as tw_owner (GP_OWNER_* in .env). Every file must be idempotent.

Site settings a file needs are written {{NAME}} and filled from .env (SETTINGS has the defaults); each value
is checked against a safe pattern first, because it lands inside DDL.

    uv run --no-project --with psycopg2-binary --with python-dotenv python db/apply.py
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")
# 006_clips.sql: where alarm clips go on HDFS, and the PXF server that reaches it
SETTINGS = {"AG_CLIP_ROOT": "argus-lake/clips", "AG_PXF_SERVER": "hdfs"}
SAFE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")


def fill(sql: str) -> str:
    for k, default in SETTINGS.items():
        v = (os.environ.get(k) or default).strip("/")
        if not SAFE.fullmatch(v) or ".." in v:
            raise SystemExit(f"{k}={v!r}: use letters, digits, _ . / - only")
        sql = sql.replace("{{" + k + "}}", v)
    return sql


def main() -> int:
    conn = psycopg2.connect(host=os.environ["GP_HOST"], port=os.environ.get("GP_PORT", "5432"),
                            dbname=os.environ.get("GP_DATABASE", "terriwatch"),
                            user=os.environ["GP_OWNER_USER"], password=os.environ["GP_OWNER_PASSWORD"],
                            connect_timeout=10)
    for f in sorted((HERE / "schema").glob("*.sql")):
        with conn, conn.cursor() as cur:
            cur.execute(fill(f.read_text()))
        print(f"applied {f.name}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
