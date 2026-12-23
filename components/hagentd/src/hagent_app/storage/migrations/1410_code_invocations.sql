-- Task-66.4: the invocations of code agents (design-code-first 9 and 14).
--
-- 1. The path of an invocation gets the value 'code': the entry function
--    of a code agent answered it. SQLite cannot change a CHECK constraint,
--    so the table is built again with the same rows, the same rowids (the
--    queue order) and the same indexes, as in migration 1360. No other
--    table refers to invocations.
-- 2. The table code_invocations holds one record for each invocation that
--    the code runtime ran: the run tree (commit SHA and dirty flag), the
--    environment build, the times, the CPU time, the captured output, the
--    checked result and the failure with its fingerprint. The row of
--    invocations keeps the router outcome. This row adds the worker side.
--
-- status is 'ok' (a valid result), 'invalid' (a result that failed the
-- checks; validation_errors lists the errors) or 'failed' (an exception, a
-- limit, a worker that did not start, or a cancel). failure names the kind
-- of a failure: 'exception', 'limit', 'invalid_result', 'start' or
-- 'cancelled'. limit_name names the limit, for example 'timeout'. The
-- failure 'outputs' goes with the status 'ok': the result was valid, but
-- the app could not set its outputs.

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
    path TEXT CHECK (path IN ('rule', 'agent_turn', 'fallback', 'code')),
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
    pipeline_version, handler_chain, parent_invocation_id, coalesced_into)
SELECT rowid, id, agent_id, queue_key, source, source_key, conversation_id,
    dry_run, request, created_at, started_at, finished_at, status, path,
    fallback_reason, error_code, error, result, agent_version, rule_id,
    rule_version, turn_id, cost_pusd, rule_detail, pipeline_version,
    handler_chain, parent_invocation_id, coalesced_into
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

CREATE TABLE code_invocations (
    invocation_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    mode TEXT NOT NULL,
    commit_sha TEXT,
    dirty INTEGER CHECK (dirty IN (0, 1)),
    build TEXT,
    worker_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    wall_ms REAL NOT NULL,
    cpu_ms REAL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'invalid', 'failed')),
    failure TEXT CHECK (failure IN (
        'exception', 'limit', 'invalid_result', 'start', 'cancelled',
        'outputs'
    )),
    limit_name TEXT,
    fingerprint TEXT,
    error TEXT,
    validation_errors TEXT,
    result TEXT,
    outputs TEXT,
    attention TEXT,
    log TEXT,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    stdout_bytes INTEGER NOT NULL DEFAULT 0,
    stderr_bytes INTEGER NOT NULL DEFAULT 0,
    output_cut INTEGER NOT NULL DEFAULT 0 CHECK (output_cut IN (0, 1))
) STRICT;

CREATE INDEX code_invocations_agent ON code_invocations (agent_id, started_at);
CREATE INDEX code_invocations_fingerprint
    ON code_invocations (agent_id, fingerprint)
    WHERE fingerprint IS NOT NULL;
