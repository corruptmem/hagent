-- TASK-147: a call of a code agent in shadow mode that needs approval now
-- waits for the approver as in live mode. approval_requests.recorded is 1
-- for the request of a write that the app records and does not carry out
-- (Prepared.recorded_only). The approver sees it, and the run of an
-- accepted request stays recorded only, also after a switch to live. The
-- agent never sees the column.
--
-- A recorded request and a live request of the same call are two
-- requests: after a switch to live, the call files a new request. So the
-- unique key of the open requests also holds the column.
--
-- The release before this migration does not read the column. It acts on
-- a recorded request as on a live request, and can carry out an accepted
-- recorded write for real. So the migration has a revert file:
-- storage/revert/20261204160511_approval_recorded_only.sql.
ALTER TABLE approval_requests ADD COLUMN recorded INTEGER NOT NULL DEFAULT 0;

DROP INDEX approval_requests_open_key;
CREATE UNIQUE INDEX approval_requests_open_key
    ON approval_requests (agent_id, dedupe_key, recorded)
    WHERE status = 'pending' AND dedupe_key IS NOT NULL;
