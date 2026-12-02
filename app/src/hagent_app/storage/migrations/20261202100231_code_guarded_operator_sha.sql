-- TASK-109 review S4: each record of a guarded change keeps the hash of
-- the operator section in effect after the decision.
--
-- operator_sha is the SHA-256 of the operator instructions (as
-- code/goal.py operator_sha computes it), read after the app applied or
-- reverted the change. When two records of one agent have different
-- hashes, the operator section changed between them. NULL: a record from
-- before this migration.

ALTER TABLE code_guarded_changes ADD COLUMN operator_sha TEXT;
