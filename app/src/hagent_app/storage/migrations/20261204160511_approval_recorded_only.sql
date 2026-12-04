-- TASK-147: a call of a code agent in shadow mode that needs approval now
-- waits for the approver as in live mode. approval_requests.recorded is 1
-- for the request of a write that the app records and does not carry out
-- (Prepared.recorded_only). The approver sees it, and the run of an
-- accepted request stays recorded only, also after a switch to live. The
-- agent never sees the column.
--
-- The release before this migration does not read the column, so it needs
-- no revert file.
ALTER TABLE approval_requests ADD COLUMN recorded INTEGER NOT NULL DEFAULT 0;
