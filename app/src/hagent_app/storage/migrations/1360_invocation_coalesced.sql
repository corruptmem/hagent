-- Task-57: coalesced invocations.
--
-- In mode queued, the router merges waiting event and schedule invocations
-- of one agent into one invocation. Each merged-away invocation ends with
-- the new status 'coalesced'. The new column coalesced_into names the
-- invocation that answered it. It is NULL for every other invocation.
--
-- SQLite cannot change a CHECK constraint, so the table is built again
-- with the same rows, the same rowids (the queue order) and the same
-- indexes. No other table refers to invocations.

CREATE TABLE invocations_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    queue_key TEXT NOT NULL,
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    conversation_id TEXT,
    dry_run INTEGER NOT NULL CHECK (dry_run IN (0, 1)),
    request TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'ok', 'fallback', 'error', 'cancelled',
        'coalesced'
    )),
    path TEXT CHECK (path IN ('rule', 'agent_turn', 'fallback')),
    fallback_reason TEXT,
    error_code TEXT,
    error TEXT,
    result TEXT,
    agent_version INTEGER,
    rule_id TEXT,
    rule_version INTEGER,
    turn_id TEXT,
    cost_pusd INTEGER NOT NULL DEFAULT 0,
    rule_detail TEXT,
    pipeline_version INTEGER,
    handler_chain TEXT,
    parent_invocation_id TEXT,
    coalesced_into TEXT
) STRICT;

INSERT INTO invocations_new (rowid, id, agent_id, queue_key, source,
    source_key, conversation_id, dry_run, request, created_at, started_at,
    finished_at, status, path, fallback_reason, error_code, error, result,
    agent_version, rule_id, rule_version, turn_id, cost_pusd, rule_detail,
    pipeline_version, handler_chain, parent_invocation_id)
SELECT rowid, id, agent_id, queue_key, source, source_key, conversation_id,
    dry_run, request, created_at, started_at, finished_at, status, path,
    fallback_reason, error_code, error, result, agent_version, rule_id,
    rule_version, turn_id, cost_pusd, rule_detail, pipeline_version,
    handler_chain, parent_invocation_id
FROM invocations;

DROP TABLE invocations;

ALTER TABLE invocations_new RENAME TO invocations;

CREATE INDEX invocations_status ON invocations (status, created_at);
CREATE INDEX invocations_agent ON invocations (agent_id, created_at);
CREATE INDEX invocations_last_result
    ON invocations (agent_id, source_key, status, dry_run, finished_at);
CREATE INDEX invocations_created ON invocations (created_at);
CREATE INDEX invocations_parent ON invocations (parent_invocation_id)
    WHERE parent_invocation_id IS NOT NULL;
CREATE INDEX invocations_coalesced ON invocations (coalesced_into)
    WHERE coalesced_into IS NOT NULL;
