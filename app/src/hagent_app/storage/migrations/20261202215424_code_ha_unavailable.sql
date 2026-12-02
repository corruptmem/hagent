-- TASK-136: an HA outage is not an agent error. A handler failure while
-- the HA state cache is not current (or in the grace time after it is
-- current again) gets the failure ha_unavailable. SQLite cannot change a
-- CHECK constraint, so this file builds the table again with the same
-- columns and indexes.

CREATE TABLE code_invocations_new (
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
        'outputs', 'missing_output', 'ha_unavailable'
    )),
    limit_name TEXT,
    fingerprint TEXT,
    error TEXT,
    validation_errors TEXT,
    result TEXT,
    outputs TEXT,
    attention TEXT,
    log TEXT,
    warnings TEXT,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    stdout_bytes INTEGER NOT NULL DEFAULT 0,
    stderr_bytes INTEGER NOT NULL DEFAULT 0,
    output_cut INTEGER NOT NULL DEFAULT 0 CHECK (output_cut IN (0, 1))
) STRICT;

INSERT INTO code_invocations_new (
    invocation_id, agent_id, kind, mode, commit_sha, dirty, build, worker_id,
    started_at, ended_at, wall_ms, cpu_ms, status, failure, limit_name,
    fingerprint, error, validation_errors, result, outputs, attention, log,
    warnings, stdout, stderr, stdout_bytes, stderr_bytes, output_cut
)
SELECT
    invocation_id, agent_id, kind, mode, commit_sha, dirty, build, worker_id,
    started_at, ended_at, wall_ms, cpu_ms, status, failure, limit_name,
    fingerprint, error, validation_errors, result, outputs, attention, log,
    warnings, stdout, stderr, stdout_bytes, stderr_bytes, output_cut
FROM code_invocations;

DROP TABLE code_invocations;

ALTER TABLE code_invocations_new RENAME TO code_invocations;

CREATE INDEX code_invocations_agent ON code_invocations (agent_id, started_at);
CREATE INDEX code_invocations_fingerprint
    ON code_invocations (agent_id, fingerprint)
    WHERE fingerprint IS NOT NULL;
