-- Revert migration 20261205123517_remove_approvals (TASK-159).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps.
--
-- The older release needs the tables approval_requests, approval_answers
-- and code_requests: it does not start without them. This file builds them
-- again from the backup tables of the migration, with the constraints and
-- the indexes of the older release. It puts back the settings 'approvals'
-- and 'guard_judge_model' (where the setting has no row) and the approval
-- rules of each definition (where the definition has none).
--
-- Limits:
--
-- - A request that the migration recorded in the audit log stays pending
--   in the rebuilt table. The older release treats it as an open request.
-- - A stall question that the migration moved to a pin is pending again,
--   and the pin stays too. The operator can answer either.
-- - A definition version that this release wrote has no backup, so it
--   gets no approval rules.
-- - A row of a backup table that refers to an agent version that no longer
--   exists fails the foreign key check: the file then stops and changes
--   nothing. The app never deletes agent versions, so this does not occur.
--
-- The file removes the row of the migration in schema_migrations, so a
-- later upgrade runs the migration again.

CREATE TABLE approval_requests (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    agent_version INTEGER NOT NULL,
    invocation_id TEXT,
    tool TEXT NOT NULL,
    summary TEXT NOT NULL,
    request TEXT NOT NULL,
    approvers TEXT NOT NULL,
    targets TEXT NOT NULL DEFAULT '[]',
    problems TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (
        status IN (
            'pending', 'accepted', 'rejected', 'answered', 'timeout',
            'failed', 'cancelled', 'expired'
        )
    ),
    finished_at TEXT,
    answered_by TEXT,
    answered_via TEXT CHECK (answered_via IN ('notification', 'api')),
    reason TEXT,
    diff TEXT,
    mode TEXT NOT NULL DEFAULT 'wait' CHECK (mode IN ('wait', 'async')),
    kind TEXT NOT NULL DEFAULT 'call' CHECK (kind IN ('call', 'question')),
    origin TEXT CHECK (origin IN ('turn', 'code')),
    tool_call_id TEXT,
    dedupe_key TEXT,
    arguments TEXT,
    question TEXT,
    answer TEXT,
    result TEXT,
    run_at TEXT,
    delivered_at TEXT,
    recorded INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (agent_id, agent_version)
        REFERENCES agent_versions (agent_id, version)
) STRICT;

INSERT INTO approval_requests SELECT * FROM approval_requests_backup;

CREATE TABLE approval_answers (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES approval_requests (id),
    received_at TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('accept', 'reject', 'answer')),
    user_id TEXT,
    via TEXT NOT NULL CHECK (via IN ('notification', 'api')),
    outcome TEXT NOT NULL CHECK (
        outcome IN ('applied', 'late', 'not_approver', 'no_user', 'app_user')
    )
) STRICT;

INSERT INTO approval_answers SELECT * FROM approval_answers_backup;

CREATE INDEX approval_requests_status ON approval_requests (status, created_at);
CREATE INDEX approval_requests_agent ON approval_requests (agent_id, created_at);
CREATE UNIQUE INDEX approval_requests_open_key
    ON approval_requests (agent_id, dedupe_key, recorded)
    WHERE status = 'pending' AND dedupe_key IS NOT NULL;
CREATE INDEX approval_requests_undelivered
    ON approval_requests (created_at)
    WHERE mode = 'async' AND delivered_at IS NULL;
CREATE INDEX approval_answers_request ON approval_answers (request_id);

CREATE TABLE code_requests (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('core', 'operator', 'packages')),
    status TEXT NOT NULL CHECK (
        status IN (
            'pending', 'applying', 'approved', 'rejected', 'revoked',
            'superseded', 'withdrawn', 'invalid'
        )
    ),
    commit_sha TEXT NOT NULL,
    blob TEXT NOT NULL,
    text TEXT NOT NULL,
    edited TEXT,
    reason TEXT NOT NULL,
    base_version INTEGER,
    result_version INTEGER,
    note TEXT,
    error TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    decided_at TEXT,
    decision_commit TEXT
) STRICT;

INSERT INTO code_requests SELECT * FROM code_requests_backup;

CREATE INDEX code_requests_agent ON code_requests (agent_id, created_at);
CREATE INDEX code_requests_kind ON code_requests (agent_id, kind, created_at);

INSERT OR IGNORE INTO app_settings (key, value, updated_at)
SELECT key, value, updated_at FROM settings_backup_task159;

UPDATE agent_versions
SET definition = json_set(
    definition,
    '$.approval',
    json((
        SELECT b.approval FROM approval_rules_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    ))
)
WHERE json_type(definition, '$.approval') IS NULL
    AND EXISTS (
        SELECT 1 FROM approval_rules_backup AS b
        WHERE b.tbl = 'agent_versions'
            AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version)
    );

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition,
    '$.approval',
    json((
        SELECT b.approval FROM approval_rules_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    ))
)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.approval') IS NULL
    AND EXISTS (
        SELECT 1 FROM approval_rules_backup AS b
        WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    );

DROP TABLE approval_requests_backup;
DROP TABLE approval_answers_backup;
DROP TABLE code_requests_backup;
DROP TABLE settings_backup_task159;
DROP TABLE approval_rules_backup;

DELETE FROM schema_migrations WHERE version = 20261205123517;
