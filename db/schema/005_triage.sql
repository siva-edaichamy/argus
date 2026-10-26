-- Alarm triage (console/ag_console/triage.py). Idempotent; never DROPs.
-- No new table: each triage and each officer verdict is an alarm action ('triaged', 'triage_verdict') on
-- ag.alarm-events, which devsink appends to ag_silver.alarm_audit with the alarm (and its triage) as detail.
-- These views turn that trail into the measure: how often the security officer agrees, per priority.

-- Every triage run, with the facts it used: auditable after the alarm is gone from the console.
CREATE OR REPLACE VIEW ag_gold.triage_run AS
SELECT alarm_id,
       at                                             AS triaged_at,
       detail->>'cam_id'                              AS cam_id,
       detail->'triage'->>'priority'                  AS priority,
       detail->'triage'->>'prior'                     AS prior_priority,
       (detail->'triage'->>'runs')::int               AS run,
       detail->'triage'->'seen'->>'person'            AS vision_person,
       detail->'triage'->'reasons'                    AS reasons,
       detail->'triage'->'facts'                      AS facts,
       -- appended (CREATE OR REPLACE VIEW only adds columns at the end): what the Activity view's triage log shows
       detail->'triage'->>'rule'                      AS rule,
       detail->'triage'->>'check'                     AS look_for,
       detail->'triage'->'seen'->>'activity'          AS vision_activity,
       detail->'triage'->>'model'                     AS model,
       (detail->'triage'->>'ms')::int                 AS ms
FROM ag_silver.alarm_audit
WHERE action = 'triaged';

-- The officer's latest verdict per alarm, on the priority they saw.
CREATE OR REPLACE VIEW ag_gold.triage_verdict AS
SELECT DISTINCT ON (alarm_id)
       alarm_id,
       at                                             AS judged_at,
       actor                                          AS judged_by,
       detail->>'cam_id'                              AS cam_id,
       detail->'triage'->>'priority'                  AS priority,
       detail->'triage'->>'verdict'                   AS verdict
FROM ag_silver.alarm_audit
WHERE action = 'triage_verdict'
ORDER BY alarm_id, at DESC;

-- Agreement per priority. Until enough alarms are judged, the triage's precision is MEASURE.
CREATE OR REPLACE VIEW ag_gold.triage_agreement AS
SELECT priority,
       count(*)                                       AS judged,
       count(*) FILTER (WHERE verdict = 'agree')      AS agreed,
       round(100.0 * count(*) FILTER (WHERE verdict = 'agree') / count(*), 1) AS agree_pct
FROM ag_gold.triage_verdict
GROUP BY priority;

GRANT SELECT ON ag_gold.triage_run, ag_gold.triage_verdict, ag_gold.triage_agreement TO tw_app;
