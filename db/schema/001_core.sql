-- Argus core schema (database `terriwatch`, the original project name) (Greenplum 7). Applied as tw_owner by db/apply.py. Idempotent; never DROPs.
-- Conventions: TIMESTAMPTZ UTC; AO+zstd for append-only facts; DISTRIBUTED BY a key inside every PK.

-- Bronze: zone events exactly as tw-vision published them to RabbitMQ (tw.zone-events), via SCDF jdbc-sink.
CREATE TABLE IF NOT EXISTS tw_bronze.zone_event (
    event_id     TEXT        NOT NULL,          -- uuid from tw-vision
    cam_id       TEXT        NOT NULL,
    track_id     TEXT        NOT NULL,          -- <cam>-<seq>, stable within one camera
    event_type   TEXT        NOT NULL,          -- enter | dwell | exit
    zone_id      TEXT,
    observed_at  TIMESTAMPTZ NOT NULL,          -- frame capture time
    box_h_px     REAL,
    score        REAL,
    payload      JSONB       NOT NULL,          -- full event, for replay and audit
    ingested_at  TIMESTAMPTZ NOT NULL DEFAULT now()
) WITH (appendoptimized=true, compresstype=zstd, compresslevel=3)
  DISTRIBUTED BY (event_id);

CREATE TABLE IF NOT EXISTS tw_bronze.camera_health (
    cam_id       TEXT        NOT NULL,
    reported_at  TIMESTAMPTZ NOT NULL,
    state        TEXT        NOT NULL,          -- live | stale | connecting
    fps          REAL,
    payload      JSONB       NOT NULL
) WITH (appendoptimized=true, compresstype=zstd, compresslevel=3)
  DISTRIBUTED BY (cam_id);

-- Silver: one row per track and per alarm; the alarm lifecycle; append-only audit.
CREATE TABLE IF NOT EXISTS tw_silver.track (
    track_id      TEXT        NOT NULL PRIMARY KEY,
    cam_id        TEXT        NOT NULL,
    first_seen    TIMESTAMPTZ NOT NULL,
    last_seen     TIMESTAMPTZ NOT NULL,
    max_box_h_px  REAL,
    mode          TEXT        NOT NULL,         -- eo | ir
    attributes    JSONB,                        -- VLM description; colour 'unknown' in IR
    incident_id   TEXT                          -- set by tw-correlate (M4)
) DISTRIBUTED BY (track_id);

CREATE TABLE IF NOT EXISTS tw_silver.alarm (
    alarm_id     TEXT        NOT NULL PRIMARY KEY,
    track_id     TEXT        NOT NULL,
    cam_id       TEXT        NOT NULL,
    zone_id      TEXT,
    state        TEXT        NOT NULL CHECK (state IN ('NEW', 'ACKNOWLEDGED', 'CLEARED')),
    raised_at    TIMESTAMPTZ NOT NULL,          -- zone entry time (latency is measured from here)
    published_at TIMESTAMPTZ,                   -- when the console showed it
    acked_at     TIMESTAMPTZ,
    acked_by     TEXT,
    cleared_at   TIMESTAMPTZ,
    disposition  TEXT,                          -- operator verdict: intruder | authorised | false_alarm
    description  JSONB
) DISTRIBUTED BY (alarm_id);

CREATE TABLE IF NOT EXISTS tw_silver.alarm_audit (
    audit_id   TEXT        NOT NULL,
    alarm_id   TEXT        NOT NULL,
    action     TEXT        NOT NULL,            -- raised | described | acknowledged | cleared
    actor      TEXT        NOT NULL,            -- operator id or service name
    at         TIMESTAMPTZ NOT NULL,
    detail     JSONB
) WITH (appendoptimized=true, compresstype=zstd, compresslevel=3)
  DISTRIBUTED BY (alarm_id);

-- The audit trail is append-only for the app role, whatever the schema default privileges say.
REVOKE UPDATE, DELETE, TRUNCATE ON tw_silver.alarm_audit FROM tw_app;

-- MEVA footage is from 2018: time windows use the newest observed event, never now().
CREATE OR REPLACE FUNCTION tw_silver.ref_ts() RETURNS TIMESTAMPTZ
LANGUAGE sql STABLE AS $$
    SELECT COALESCE(max(observed_at), now()) FROM tw_bronze.zone_event
$$;

-- Gold: false alarms per camera-hour (primary KPI), from operator dispositions.
CREATE OR REPLACE VIEW tw_gold.fa_hourly AS
SELECT cam_id,
       date_trunc('hour', raised_at)                         AS hour,
       count(*)                                              AS alarms,
       count(*) FILTER (WHERE disposition = 'false_alarm')   AS false_alarms
FROM tw_silver.alarm
GROUP BY 1, 2;

-- Gold: alarm latency, zone entry -> console.
CREATE OR REPLACE VIEW tw_gold.alarm_latency AS
SELECT cam_id, alarm_id, raised_at,
       extract(epoch FROM published_at - raised_at)          AS latency_s
FROM tw_silver.alarm
WHERE published_at IS NOT NULL;

GRANT SELECT ON tw_gold.fa_hourly, tw_gold.alarm_latency TO tw_app;
GRANT EXECUTE ON FUNCTION tw_silver.ref_ts() TO tw_app;
