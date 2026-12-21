TRUNCATE TABLE evidence_metadata, event_steps, audit_logs, inspection_events RESTART IDENTITY CASCADE;
UPDATE cameras SET "todayEvents" = 0, "aiStatus" = 'processing';
SELECT COUNT(*) AS events FROM inspection_events;
