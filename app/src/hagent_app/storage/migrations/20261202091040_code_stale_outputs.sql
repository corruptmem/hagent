-- TASK-126: the stale-outputs warning of each code agent.
--
-- The wake service adds one error reason for a new set of stale required
-- outputs of a code agent. This table holds the set that it reported last:
-- fingerprint is 'stale_outputs:<keys>', keys the sorted keys (JSON array).
-- The same set adds no second reason, also after an app restart.
--
-- cleared_at is the time when no output of the set was stale any more, or
-- NULL while the warning is open. A set with no new key warns again only
-- after the warning stayed clear for one hour, so an output that goes stale
-- and fresh again and again cannot start a turn each time.
--
-- recheck_attempt is the attempt_at of the fix attempt (code_fingerprints)
-- that the service reported the set again for: once for each attempt, when
-- the set is still stale one staleness duration after the new worker took
-- over.

CREATE TABLE code_stale_outputs (
    agent_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    keys TEXT NOT NULL,
    reported_at TEXT NOT NULL,
    cleared_at TEXT,
    recheck_attempt TEXT
) STRICT;
