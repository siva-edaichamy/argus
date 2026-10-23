-- Protected zones and zone policies, edited in the console, applied live by tw-vision.
-- Idempotent; never DROPs. A zone is per camera (image coordinates); a policy is shared across cameras.

-- Shared settings: when a zone is armed and what counts as an intrusion.
CREATE TABLE IF NOT EXISTS tw_silver.zone_policy (
    policy_id     TEXT        NOT NULL PRIMARY KEY,
    name          TEXT        NOT NULL,
    schedule      JSONB       NOT NULL,          -- {"mode":"always"} | {"mode":"window","start":"18:00","end":"06:00","days":[0..6]}
    dwell_s       REAL        NOT NULL,          -- area zones: seconds inside before an alarm
    min_height_px REAL        NOT NULL DEFAULT 0, -- ignore people smaller than this (far away / spurious)
    min_score     REAL        NOT NULL DEFAULT 0, -- ignore tracks whose best detector score is below this
    retired       BOOLEAN     NOT NULL DEFAULT false,
    updated_at    TIMESTAMPTZ NOT NULL,
    updated_by    TEXT        NOT NULL
) DISTRIBUTED BY (policy_id);

-- Geometry per camera. zone_id is unique within a camera (events and history already use z1, z2 ...).
CREATE TABLE IF NOT EXISTS tw_silver.zone (
    cam_id      TEXT        NOT NULL,
    zone_id     TEXT        NOT NULL,
    name        TEXT        NOT NULL,
    kind        TEXT        NOT NULL CHECK (kind IN ('area', 'tripwire', 'exclusion')),
    points      JSONB       NOT NULL,            -- [[x,y],...] normalised 0..1; tripwire = 2 points
    direction   INT         NOT NULL DEFAULT 1,  -- tripwire: +1 = left of p1->p2 is inside, -1 = right
    policy_id   TEXT,                            -- null for exclusion zones
    enabled     BOOLEAN     NOT NULL DEFAULT true,
    retired     BOOLEAN     NOT NULL DEFAULT false,
    version     INT         NOT NULL DEFAULT 1,
    updated_at  TIMESTAMPTZ NOT NULL,
    updated_by  TEXT        NOT NULL,
    PRIMARY KEY (cam_id, zone_id)
) DISTRIBUTED BY (cam_id);

-- Who changed what protection, and when. Append-only for the app role.
CREATE TABLE IF NOT EXISTS tw_silver.zone_audit (
    audit_id   TEXT        NOT NULL,
    entity     TEXT        NOT NULL,             -- zone | policy
    entity_id  TEXT        NOT NULL,             -- cam/zone or policy id
    action     TEXT        NOT NULL,             -- created | updated | retired | applied
    actor      TEXT        NOT NULL,
    at         TIMESTAMPTZ NOT NULL,
    before     JSONB,
    after      JSONB
) WITH (appendoptimized=true, compresstype=zstd, compresslevel=3)
  DISTRIBUTED BY (entity_id);

REVOKE UPDATE, DELETE, TRUNCATE ON tw_silver.zone_audit FROM tw_app;
GRANT SELECT, INSERT, UPDATE ON tw_silver.zone, tw_silver.zone_policy TO tw_app;
GRANT SELECT, INSERT ON tw_silver.zone_audit TO tw_app;
