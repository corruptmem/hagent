-- TASK-82.4: one issues digest for errors, attention requests and warnings.
--
-- - code_invocations.warnings: the warnings that the agent code logged
--   during the invocation (JSON array, or NULL). The worker merges them by
--   their source and place, with a count and the newest text.
-- - code_fingerprints.shown_count: the count of issues turns that took the
--   fingerprint (a delivery). The wake service waits a backoff after each
--   delivery before the next one: 10 minutes times 1.5 to the power
--   shown_count - 1, at most 2 hours.
-- - code_fingerprints.shown_at: the start time of the last delivery.
--
-- A row now starts at the first delivery. The rows of attention requests
-- have the fingerprint attention:<hash of the text>.
--
-- blocked_at now marks a fingerprint with an HA repair issue: three issues
-- turns did not fix it. The issue is a notification only: the fingerprint
-- still wakes the agent. The old blocks become such marks, and their
-- failures wake the agent again.

ALTER TABLE code_invocations ADD COLUMN warnings TEXT;
ALTER TABLE code_fingerprints ADD COLUMN shown_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE code_fingerprints ADD COLUMN shown_at TEXT;
