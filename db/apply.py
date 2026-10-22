"""Apply db/schema/*.sql in order as tw_owner (GP_OWNER_* in .env). Every file must be idempotent.

    uv run --no-project --with psycopg2-binary --with python-dotenv python db/apply.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")


def main() -> int:
    conn = psycopg2.connect(host=os.environ["GP_HOST"], port=os.environ.get("GP_PORT", "5432"),
                            dbname=os.environ.get("GP_DATABASE", "terriwatch"),
                            user=os.environ["GP_OWNER_USER"], password=os.environ["GP_OWNER_PASSWORD"],
                            connect_timeout=10)
    for f in sorted((HERE / "schema").glob("*.sql")):
        with conn, conn.cursor() as cur:
            cur.execute(f.read_text())
        print(f"applied {f.name}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
