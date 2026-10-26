"""Create the Argus database, roles and schemas on a new Greenplum, once, as a superuser.

    uv run --no-project --with psycopg2-binary --with python-dotenv python db/bootstrap.py

Run before db/apply.py on a cluster that has never held Argus. Where the cluster has PXF, it also enables it
in the database and lets tw_owner create PXF tables, for alarm clips on HDFS (006_clips.sql). Reads the role
names and passwords from the repo .env (GP_OWNER_USER/GP_OWNER_PASSWORD, GP_USER/GP_PASSWORD) and the
superuser from GP_ADMIN_USER (default gpadmin) and GP_ADMIN_PASSWORD, prompting for the password if it is
not set; neither is stored.
Idempotent and brownfield-safe: creates what is missing, never DROPs, never changes an existing role's
password. The privileges match the dev cluster: tw_owner owns the schemas, tw_app may read, insert and
update the tables tw_owner creates there (001_core.sql then takes UPDATE back on the audit table).
"""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from psycopg2 import sql

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")
SCHEMAS = ("ag_bronze", "ag_silver", "ag_gold")


def connect(dbname: str, user: str, password: str):
    conn = psycopg2.connect(host=os.environ["GP_HOST"], port=os.environ.get("GP_PORT", "5432"), dbname=dbname,
                            user=user, password=password, connect_timeout=10)
    conn.autocommit = True  # CREATE DATABASE cannot run inside a transaction
    return conn


def main() -> int:
    db = os.environ.get("GP_DATABASE", "terriwatch")
    owner, app = os.environ.get("GP_OWNER_USER", "tw_owner"), os.environ.get("GP_USER", "tw_app")
    admin = os.environ.get("GP_ADMIN_USER", "gpadmin")
    admin_pw = os.environ.get("GP_ADMIN_PASSWORD") or getpass.getpass(f"Greenplum password for {admin}: ")

    with connect("postgres", admin, admin_pw) as conn, conn.cursor() as cur:
        for role, pw in ((owner, os.environ["GP_OWNER_PASSWORD"]), (app, os.environ["GP_PASSWORD"])):
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone():
                print(f"role {role}: exists, left as is")
                continue
            cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(pw)))
            print(f"role {role}: created")
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,))
        if cur.fetchone():
            print(f"database {db}: exists, left as is")
        else:
            cur.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(db), sql.Identifier(owner)))
            print(f"database {db}: created")
        cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db), sql.Identifier(app)))

    with connect(db, admin, admin_pw) as conn, conn.cursor() as cur:
        o, a = sql.Identifier(owner), sql.Identifier(app)
        for s in map(sql.Identifier, SCHEMAS):
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(s, o))
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(s, a))
            cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} "
                                "GRANT SELECT, INSERT, UPDATE ON TABLES TO {}").format(o, s, a))
        print(f"schemas {', '.join(SCHEMAS)}: ready (owner {owner}, {app} may read, insert, update)")
        # Alarm clips go to HDFS through PXF (006_clips.sql). Optional: without PXF on the cluster, clips stay off.
        cur.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'pxf'")
        if cur.fetchone():
            cur.execute("CREATE EXTENSION IF NOT EXISTS pxf")
            cur.execute(sql.SQL("GRANT SELECT, INSERT ON PROTOCOL pxf TO {}").format(o))
            print(f"pxf: ready ({owner} may create PXF external tables); alarm clips also need the HDFS "
                  "directory, see docs/lab-setup.md")
        else:
            print("pxf: not installed on this cluster; alarm clips stay off")
    print("next: db/apply.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
