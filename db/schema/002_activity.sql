-- Activity record for the dashboard and the Ask agent. Idempotent; never DROPs.
-- Sources: tw.zone-events -> tw_bronze.zone_event, tw.tracks -> tw_silver.track,
--          tw.alarm-events -> tw_silver.alarm (+ alarm_audit). Loaded by SCDF jdbc-sink (dev: tw_console.devsink).

-- Track summaries: which zones the person entered, how many detection frames backed the track.
ALTER TABLE tw_silver.track ADD COLUMN IF NOT EXISTS cam_name TEXT;
ALTER TABLE tw_silver.track ADD COLUMN IF NOT EXISTS zones    TEXT[];
ALTER TABLE tw_silver.track ADD COLUMN IF NOT EXISTS hits     INT;

-- An alarm is per camera and can gather several people while it is open.
ALTER TABLE tw_silver.alarm ADD COLUMN IF NOT EXISTS cam_name TEXT;
ALTER TABLE tw_silver.alarm ADD COLUMN IF NOT EXISTS zones    TEXT[];
ALTER TABLE tw_silver.alarm ADD COLUMN IF NOT EXISTS people   INT;
ALTER TABLE tw_silver.alarm ADD COLUMN IF NOT EXISTS score    REAL;

-- Ingest bookkeeping lets the loader resume without double-counting.
ALTER TABLE tw_silver.track ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMPTZ DEFAULT now();

-- Gold: one row per zone entry (a person's feet inside a protected zone for the dwell time).
CREATE OR REPLACE VIEW tw_gold.zone_entry AS
SELECT e.event_id, e.cam_id, e.payload->>'cam_name' AS cam_name, e.zone_id,
       e.payload->>'zone_name' AS zone_name, e.track_id, e.observed_at, e.box_h_px, e.score,
       e.payload->>'mode' AS mode
FROM tw_bronze.zone_event e
WHERE e.event_type = 'enter' AND e.zone_id <> 'z-all';  -- z-all: the whole-view default used before real zones

-- Gold: alarms with the operator-response measures.
CREATE OR REPLACE VIEW tw_gold.alarm_response AS
SELECT a.alarm_id, a.cam_id, a.cam_name, a.zones, a.people, a.score, a.state, a.raised_at, a.published_at,
       a.acked_at, a.acked_by, a.cleared_at, a.disposition,
       extract(epoch FROM a.published_at - a.raised_at) AS latency_s,
       extract(epoch FROM a.acked_at     - a.raised_at) AS time_to_ack_s,
       extract(epoch FROM a.cleared_at   - a.raised_at) AS time_to_clear_s
FROM tw_silver.alarm a;

GRANT SELECT ON tw_gold.zone_entry, tw_gold.alarm_response TO tw_app;
