-- Decline reasons of rules (task-38, design sections 10.4 and 10.8).
--
-- A rule that declines passes the invocation to an agent turn. The reason
-- (for example "python: the script timed out") goes to the statistics of
-- the rule version, and to the invocation record for the trace.

ALTER TABLE rule_stats ADD COLUMN last_decline TEXT;
ALTER TABLE rule_stats ADD COLUMN last_decline_at TEXT;
ALTER TABLE invocations ADD COLUMN rule_detail TEXT;
