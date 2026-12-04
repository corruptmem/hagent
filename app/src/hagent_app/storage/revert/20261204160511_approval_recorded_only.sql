-- Revert migration 20261204160511_approval_recorded_only (TASK-147).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release does not read approval_requests.recorded. It acts on
-- a recorded request as on a live request. After an accept, it can carry
-- out the write for real. So the file does these steps in this order:
--
-- 1. Each recorded request that is still open gets the status failed: a
--    pending request, and an accepted async request that the app did not
--    deliver yet (the app runs such a request at start). A recorded
--    request that is finished stays as it is.
-- 2. The unique key of the open requests gets its old columns back. This
--    step comes after step 1: the old key refuses two pending requests of
--    the same call (one recorded, one live).
-- 3. The column recorded goes away, so a later upgrade can add it again.
-- 4. The row of the migration in schema_migrations goes away, so a later
--    upgrade runs the migration again.

UPDATE approval_requests
SET status = 'failed',
    finished_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'),
    reason = 'the app went back to an older release'
WHERE recorded = 1
    AND (
        status = 'pending'
        OR (status = 'accepted' AND mode = 'async' AND delivered_at IS NULL)
    );

DROP INDEX approval_requests_open_key;
CREATE UNIQUE INDEX approval_requests_open_key
    ON approval_requests (agent_id, dedupe_key)
    WHERE status = 'pending' AND dedupe_key IS NOT NULL;

ALTER TABLE approval_requests DROP COLUMN recorded;

DELETE FROM schema_migrations WHERE version = 20261204160511;
