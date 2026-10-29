-- Hub and spoke (2026-10-29): every record says which site it came from, and the hub keeps the fleet.
-- Sites run the alarm path locally; ag-uplink forwards their streams to the hub, where ag-hub-ingest writes
-- them here. Idempotent; never DROPs. Rows recorded before sites existed have site_id NULL (shown as "dev").

ALTER TABLE ag_bronze.zone_event  ADD COLUMN IF NOT EXISTS site_id TEXT;
ALTER TABLE ag_silver.track       ADD COLUMN IF NOT EXISTS site_id TEXT;
ALTER TABLE ag_silver.alarm       ADD COLUMN IF NOT EXISTS site_id TEXT;
ALTER TABLE ag_silver.alarm_audit ADD COLUMN IF NOT EXISTS site_id TEXT;
ALTER TABLE ag_silver.handoff     ADD COLUMN IF NOT EXISTS site_id TEXT;

-- The fleet: one row per site, upserted from each heartbeat. `kind` is real | simulated, so a simulated site
-- is never mistaken for a facility.
CREATE TABLE IF NOT EXISTS ag_silver.site (
    site_id        TEXT        NOT NULL PRIMARY KEY,
    name           TEXT        NOT NULL,
    kind           TEXT        NOT NULL DEFAULT 'real',
    region         TEXT,
    first_heard    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_heard     TIMESTAMPTZ NOT NULL,
    version        TEXT,                        -- what the site reports it runs
    cameras_total  INT,
    cameras_live   INT,
    backlog        INT,                         -- events waiting at the site when it last reported
    detail         JSONB
) DISTRIBUTED BY (site_id);

-- Heartbeats, append-only: link history and uptime per site.
CREATE TABLE IF NOT EXISTS ag_bronze.site_heartbeat (
    site_id       TEXT        NOT NULL,
    sent_at       TIMESTAMPTZ NOT NULL,         -- site clock
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload       JSONB       NOT NULL
) WITH (appendoptimized=true, compresstype=zstd, compresslevel=3)
  DISTRIBUTED BY (site_id);

-- Fleet management, set from the operations centre: each site's ring and settings, and what each ring
-- should run. Sites pull this when their link allows; nothing is pushed into a site.
CREATE TABLE IF NOT EXISTS ag_silver.site_config (
    site_id         TEXT        NOT NULL PRIMARY KEY,
    ring            TEXT        NOT NULL DEFAULT 'broad',   -- canary | early | broad
    bandwidth_kbps  INT,                                    -- uplink cap; NULL = no cap
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by      TEXT
) DISTRIBUTED BY (site_id);

CREATE TABLE IF NOT EXISTS ag_silver.fleet_ring (
    ring             TEXT        NOT NULL PRIMARY KEY,
    position         INT         NOT NULL,                  -- rollout order
    desired_version  TEXT,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by       TEXT
) DISTRIBUTED BY (ring);

INSERT INTO ag_silver.fleet_ring (ring, position) VALUES ('canary', 1), ('early', 2), ('broad', 3)
ON CONFLICT (ring) DO NOTHING;

CREATE TABLE IF NOT EXISTS ag_silver.fleet_audit (
    audit_id  TEXT        NOT NULL,
    at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor     TEXT        NOT NULL,
    action    TEXT        NOT NULL,             -- ring | settings | release
    target    TEXT        NOT NULL,             -- site or ring
    detail    JSONB
) WITH (appendoptimized=true, compresstype=zstd, compresslevel=3)
  DISTRIBUTED BY (audit_id);

-- Where ag-hub-ingest is in the hub stream, committed with the rows it wrote: a restart resumes exactly.
CREATE TABLE IF NOT EXISTS ag_silver.ingest_offset (
    stream      TEXT        NOT NULL PRIMARY KEY,
    "offset"    BIGINT      NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
) DISTRIBUTED BY (stream);

GRANT SELECT, INSERT, UPDATE ON ag_silver.site, ag_silver.site_config, ag_silver.fleet_ring,
    ag_silver.ingest_offset TO tw_app;
GRANT SELECT, INSERT ON ag_bronze.site_heartbeat, ag_silver.fleet_audit TO tw_app;
