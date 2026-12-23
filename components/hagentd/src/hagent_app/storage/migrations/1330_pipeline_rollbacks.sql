-- Task-51.4: the automatic pipeline rollback and the daily change limit
-- (ADR 2026-11-22).
--
-- pipeline_versions.changes is the number of handler changes in a version.
-- self.change_pipeline (task-51.3) makes several changes in one version; the
-- limit guardrails.max_pipeline_changes_per_day counts the changes, not the
-- versions. Older versions count as one change each.
--
-- pipeline_rollbacks holds one row for each automatic rollback that the
-- app made or tried. The row is the audit record and the pending notice to
-- the fallback:
--
-- - watched_version: the current pipeline version when the app found the
--   rise. first_version: the first version that the rollback reverted
--   (the first version after the last good version).
-- - target_version: the last good version. new_version: the version that
--   the rollback wrote (author 'app'). It is NULL when the rollback was
--   blocked.
-- - outcome: 'rolled_back' or 'blocked' (the target could not be restored).
-- - reason: the text for the fallback. metrics: the rates and mean costs
--   before and after the change, as JSON.
-- - notified_at and notified_invocation: the fallback turn that got the
--   notice. NULL while the notice waits.

CREATE TABLE pipeline_rollbacks (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    watched_version INTEGER NOT NULL,
    first_version INTEGER NOT NULL,
    target_version INTEGER NOT NULL,
    new_version INTEGER,
    outcome TEXT NOT NULL CHECK (outcome IN ('rolled_back', 'blocked')),
    reason TEXT NOT NULL,
    metrics TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notified_at TEXT,
    notified_invocation TEXT
) STRICT;

CREATE INDEX pipeline_rollbacks_agent ON pipeline_rollbacks (agent_id, watched_version);

ALTER TABLE pipeline_versions ADD COLUMN changes INTEGER NOT NULL DEFAULT 1;
