-- TASK-159: the app has no approvals, no change requests and no guard
-- judge. This migration removes their data from the store.
--
-- Terms:
--
-- - Held call: a row of approval_requests with kind 'call'. A tool call
--   waited in it for an approver.
-- - Change request: a row of code_requests. A code agent asked in it for a
--   change of its core, of its operator instructions or of its packages.
-- - Stall question: a pending question of the app to the operator about a
--   paused goal. Its text starts with 'The agent paused its goal: '. The
--   goal file of the agent holds its ID (escalation_request).
--
-- Steps:
--
-- 1. Copy each removed table to a backup table: approval_requests_backup,
--    approval_answers_backup and code_requests_backup. The copies have no
--    constraints, so no later change of an agent fails on them.
-- 2. Move each pending stall question to a pinned chat message of the
--    agent. The pin keeps the ID of the question, so the goal file finds
--    it: a reply to the pin resumes the goal (TASK-159). The TASK-158
--    migration moved the other pending questions already.
-- 3. Write one denied row of tool_audit for each other pending request
--    (held calls and questions) and for each pending change request, with
--    the reason code 'approvals_removed'. The audit log keeps them. A
--    request with such a row already (a second run after the revert) gets
--    no second row.
-- 4. Drop the tables approval_answers, approval_requests and code_requests.
-- 5. Copy the settings 'approvals' and 'guard_judge_model' to
--    settings_backup_task159, then delete them.
-- 6. Copy the approval rules of each definition (the 'approval' object) to
--    approval_rules_backup, then remove them. The definition model also
--    drops the field on load, so an old client and an old agent.toml still
--    load.
--
-- The release before this migration needs the dropped tables: it does not
-- start without them. The file
-- storage/revert/20261205123517_remove_approvals.sql builds them again from
-- the backup tables (app/README.md, "How to revert a migration").

-- 1. The backup tables.
CREATE TABLE approval_requests_backup AS SELECT * FROM approval_requests;
CREATE TABLE approval_answers_backup AS SELECT * FROM approval_answers;
CREATE TABLE code_requests_backup AS SELECT * FROM code_requests;

-- 2. The pending stall questions become pins with the same ID.
INSERT INTO code_chat_posts (id, agent_id, turn_id, invocation_id, origin, text,
                             created_at)
SELECT
    r.id,
    r.agent_id,
    NULL,
    r.invocation_id,
    'migration',
    json_extract(r.question, '$.question'),
    r.created_at
FROM approval_requests AS r
WHERE r.mode = 'async' AND r.kind = 'question' AND r.status = 'pending'
    AND json_extract(r.question, '$.question') LIKE 'The agent paused its goal: %'
    AND NOT EXISTS (SELECT 1 FROM code_chat_posts AS p WHERE p.id = r.id);

INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)
SELECT
    r.id,
    r.agent_id,
    'post-' || r.id,
    'Goal paused: the agent needs the operator',
    r.created_at
FROM approval_requests AS r
JOIN code_chat_posts AS p ON p.id = r.id AND p.origin = 'migration'
WHERE r.mode = 'async' AND r.kind = 'question' AND r.status = 'pending'
    AND json_extract(r.question, '$.question') LIKE 'The agent paused its goal: %'
    AND NOT EXISTS (SELECT 1 FROM code_pins AS c WHERE c.id = r.id);

-- 3. The audit rows of the other pending requests.
INSERT INTO tool_audit (created_at, finished_at, agent_id, agent_version,
                        invocation_id, tool, level, request, decision,
                        reason_code, reason, status, origin)
SELECT
    strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    r.agent_id,
    r.agent_version,
    r.invocation_id,
    r.tool,
    'approval',
    json_object(
        'approval_request_id', r.id,
        'kind', r.kind,
        'mode', r.mode,
        'created_at', r.created_at,
        'request', json(r.request),
        'arguments', json(r.arguments),
        'question', json(r.question)
    ),
    'denied',
    'approvals_removed',
    'the app removed the approvals (TASK-159); the held request did not run',
    'denied',
    CASE WHEN r.origin = 'code' THEN 'code' END
FROM approval_requests AS r
WHERE r.status = 'pending'
    AND r.id NOT IN (SELECT id FROM code_pins)
    -- A second run after the revert writes no second row.
    AND NOT EXISTS (
        SELECT 1 FROM tool_audit AS a
        WHERE a.reason_code = 'approvals_removed'
            AND json_extract(a.request, '$.approval_request_id') = r.id
    );

INSERT INTO tool_audit (created_at, finished_at, agent_id, agent_version,
                        invocation_id, tool, level, request, decision,
                        reason_code, reason, status, origin)
SELECT
    strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    q.agent_id,
    (SELECT max(v.version) FROM agent_versions AS v WHERE v.agent_id = q.agent_id),
    NULL,
    'change_request.' || q.kind,
    'change_request',
    json_object(
        'change_request_id', q.id,
        'kind', q.kind,
        'status', q.status,
        'commit_sha', q.commit_sha,
        'reason', q.reason,
        'text', q.text,
        'created_at', q.created_at
    ),
    'denied',
    'approvals_removed',
    'the app removed the change requests (TASK-159); the agent edits [core] '
        || 'and env/ directly',
    'denied',
    NULL
FROM code_requests AS q
WHERE q.status IN ('pending', 'applying')
    AND EXISTS (SELECT 1 FROM agent_versions AS v WHERE v.agent_id = q.agent_id)
    -- A second run after the revert writes no second row.
    AND NOT EXISTS (
        SELECT 1 FROM tool_audit AS a
        WHERE a.reason_code = 'approvals_removed'
            AND json_extract(a.request, '$.change_request_id') = q.id
    );

-- 4. The removed tables.
DROP TABLE approval_answers;
DROP TABLE approval_requests;
DROP TABLE code_requests;

-- 5. The removed settings.
CREATE TABLE settings_backup_task159 (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO settings_backup_task159 (key, value, updated_at)
SELECT key, value, updated_at FROM app_settings
WHERE key IN ('approvals', 'guard_judge_model');

DELETE FROM app_settings WHERE key IN ('approvals', 'guard_judge_model');

-- 6. The approval rules of the definitions. tbl: agent_versions or agents.
-- row_key: the JSON array of the primary key ([agent_id, version] or [id]).
CREATE TABLE approval_rules_backup (
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    approval TEXT NOT NULL,
    PRIMARY KEY (tbl, row_key)
) STRICT;

INSERT OR IGNORE INTO approval_rules_backup (tbl, row_key, approval)
SELECT 'agent_versions', json_array(agent_id, version),
    json_extract(definition, '$.approval')
FROM agent_versions
WHERE json_type(definition, '$.approval') = 'object';

INSERT OR IGNORE INTO approval_rules_backup (tbl, row_key, approval)
SELECT 'agents', json_array(id), json_extract(builtin_definition, '$.approval')
FROM agents
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.approval') = 'object';

UPDATE agent_versions
SET definition = json_remove(definition, '$.approval')
WHERE json_type(definition, '$.approval') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(builtin_definition, '$.approval')
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.approval') IS NOT NULL;
