-- Following people across cameras (M4). Idempotent; never DROPs.
-- Greenplum holds the record of each link, never a fingerprint or a crop: those live only in the console's
-- follower (GemFire in the target) and are dropped when the walking window passes or the incident closes.

ALTER TABLE ag_silver.alarm ADD COLUMN IF NOT EXISTS incident_id TEXT;  -- shared by alarms linked by a handoff

-- One row per handoff: a person who left one camera possibly arrived on a linked camera.
CREATE TABLE IF NOT EXISTS ag_silver.handoff (
    handoff_id  TEXT        NOT NULL PRIMARY KEY,
    from_track  TEXT        NOT NULL,
    from_cam    TEXT        NOT NULL,
    to_track    TEXT        NOT NULL,
    to_cam      TEXT        NOT NULL,
    left_at     TIMESTAMPTZ NOT NULL,           -- last seen on from_cam
    arrived_at  TIMESTAMPTZ NOT NULL,           -- first seen on to_cam
    walk_s      REAL,                           -- negative when the two views overlap
    similarity  REAL        NOT NULL,           -- OSNet-AIN cosine similarity of the two fingerprints
    runner_up   REAL,                           -- next-best candidate, if any
    candidates  INT,                            -- people inside the walking window
    linked_at   TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ DEFAULT now()
) DISTRIBUTED BY (handoff_id);

GRANT SELECT, INSERT ON ag_silver.handoff TO tw_app;
