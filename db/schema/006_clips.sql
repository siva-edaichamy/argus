-- Alarm clips on HDFS (user request 2026-10-26): a short clip of each alarm that needs review, kept in the
-- data lake. Greenplum is the only component that touches HDFS, through PXF and the cluster's `hdfs` server,
-- as in fusion_int (deploy/pxf/README.md there): the console needs no Hadoop client and no route to Hadoop.
-- One Parquet row per clip, the MP4 in `video`. PXF names the files and cannot delete them: retention is an
-- HDFS job (see docs/lab-setup.md). The lake path and PXF server come from .env (db/apply.py fills them in):
-- {{AG_CLIP_ROOT}} (default argus-lake/clips) and {{AG_PXF_SERVER}} (default hdfs). The directory must exist
-- and belong to the PXF service user before the first clip; an HDFS admin creates it once.
-- Idempotent. When the location changes, only the two external-table definitions Argus made are replaced;
-- the files already on HDFS stay where they are.

DO $$
DECLARE
    loc  text := 'pxf://{{AG_CLIP_ROOT}}?PROFILE=hdfs:parquet&SERVER={{AG_PXF_SERVER}}';
    cols text := '(alarm_id text, incident_id text, cam_id text, cam_name text, priority text, raised_at timestamptz,
                   clip_start timestamptz, clip_end timestamptz, content_type text, bytes integer, sha256 text,
                   stored_at timestamptz, video bytea)';
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pxf') THEN
        RAISE NOTICE 'PXF is not installed in this database: alarm clips stay off (db/bootstrap.py, docs/lab-setup.md)';
        RETURN;
    END IF;
    IF to_regclass('ag_bronze.clip_out') IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM pg_foreign_table
        WHERE ftrelid = to_regclass('ag_bronze.clip_out') AND ('location_uris=' || loc) = ANY (ftoptions)) THEN
        EXECUTE 'DROP EXTERNAL TABLE ag_bronze.clip_out';  -- Argus's own definition; HDFS files are untouched
        EXECUTE 'DROP EXTERNAL TABLE IF EXISTS ag_bronze.clip';
    END IF;
    IF to_regclass('ag_bronze.clip_out') IS NULL THEN
        EXECUTE 'CREATE WRITABLE EXTERNAL TABLE ag_bronze.clip_out ' || cols
             || ' LOCATION (' || quote_literal(loc) || ') FORMAT ''CUSTOM'' (FORMATTER=''pxfwritable_export'')'
             || ' DISTRIBUTED BY (alarm_id)';
    END IF;
    IF to_regclass('ag_bronze.clip') IS NULL THEN
        -- IGNORE_MISSING_PATH: reads return nothing, not an error, before the first clip is written
        EXECUTE 'CREATE EXTERNAL TABLE ag_bronze.clip ' || cols
             || ' LOCATION (' || quote_literal(loc || '&IGNORE_MISSING_PATH=true') || ')'
             || ' FORMAT ''CUSTOM'' (FORMATTER=''pxfwritable_import'')';
    END IF;
    EXECUTE 'GRANT INSERT ON ag_bronze.clip_out TO tw_app';
    EXECUTE 'GRANT SELECT ON ag_bronze.clip TO tw_app';
END $$;
