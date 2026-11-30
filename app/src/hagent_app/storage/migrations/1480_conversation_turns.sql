-- TASK-71: the cost and the trace of the conversation turns of code agents.
--
-- 1. The path of an invocation gets the value 'conversation': a
--    conversation turn of a code agent answered it, or it is such a turn.
--    SQLite cannot change a CHECK constraint, so the table is built again
--    with the same rows, the same rowids (the queue order) and the same
--    indexes, as in migration 1410. No other table refers to invocations.
-- 2. Each conversation turn gets an invocation row. Its ID is the meter ID
--    of the turn, 'code-<agent ID>-<turn ID>', so that the provider calls
--    and the audit rows of the turn link to it. Its source is 'wake:' and
--    the wake reasons of the turn, joined with '+'. Its queue_key is
--    '<agent ID>/wake' and its source_key is 'wake'. The router never runs
--    these rows. This migration writes the rows of the earlier turns from
--    code_turns and from the meter, with the current definition version of
--    the agent (code_turns does not keep the version of a turn). The wake service writes the rows of new
--    turns.
-- 3. The chat invocations of code agents (source 'chat', path 'code') get
--    the path 'conversation'. The test invocations keep the path 'code'.
-- 4. The table code_turn_tool_calls holds each tool call of a conversation
--    turn, from the Pydantic AI messages of the run. result holds at most
--    a fixed count of characters; result_chars is the full length, and
--    cut = 1 when the row holds less.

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
    path TEXT CHECK (path IN (
        'rule', 'agent_turn', 'fallback', 'code', 'conversation'
    )),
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
    dry_run, request, created_at, started_at, finished_at, status,
    CASE WHEN path = 'code' AND source = 'chat' THEN 'conversation'
        ELSE path END,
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

INSERT INTO invocations (id, agent_id, queue_key, source, source_key,
    dry_run, request, created_at, started_at, finished_at, status, path,
    error_code, error, result, cost_pusd, agent_version)
SELECT
    'code-' || t.agent_id || '-' || t.id,
    t.agent_id,
    t.agent_id || '/wake',
    'wake:' || COALESCE(
        (SELECT group_concat(r.value, '+') FROM json_each(t.reasons) r), ''
    ),
    'wake',
    0,
    json_object(
        'agent_id', t.agent_id,
        'source', 'wake:' || COALESCE(
            (SELECT group_concat(r.value, '+') FROM json_each(t.reasons) r), ''
        ),
        'turn_id', t.id,
        'reasons', json(t.reasons),
        'chat', (
            SELECT json_group_array(json_extract(c.value, '$.invocation_id'))
            FROM json_each(t.wake, '$.chat') c
        )
    ),
    t.started_at,
    t.started_at,
    t.ended_at,
    CASE t.status
        WHEN 'ok' THEN 'ok'
        WHEN 'failed' THEN 'error'
        WHEN 'interrupted' THEN 'cancelled'
        ELSE 'running'
    END,
    'conversation',
    CASE t.status
        WHEN 'failed' THEN (
            CASE WHEN t.error LIKE 'budget: %' THEN 'budget'
                ELSE 'turn_failed' END
        )
        WHEN 'interrupted' THEN 'interrupted'
        ELSE NULL
    END,
    t.error,
    CASE WHEN t.reply IS NULL THEN NULL ELSE json_quote(t.reply) END,
    (
        SELECT COALESCE(SUM(p.cost_pusd), 0) FROM provider_calls p
        WHERE p.invocation_id = 'code-' || t.agent_id || '-' || t.id
    ),
    (SELECT a.current_version FROM agents a WHERE a.id = t.agent_id)
FROM code_turns t
WHERE t.agent_id IN (SELECT id FROM agents)
    AND NOT EXISTS (
        SELECT 1 FROM invocations i
        WHERE i.id = 'code-' || t.agent_id || '-' || t.id
    )
ORDER BY t.id;

CREATE TABLE code_turn_tool_calls (
    invocation_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    tool_call_id TEXT,
    tool TEXT NOT NULL,
    arguments TEXT NOT NULL,
    ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
    error_code TEXT,
    result TEXT NOT NULL,
    result_chars INTEGER NOT NULL,
    cut INTEGER NOT NULL CHECK (cut IN (0, 1)),
    PRIMARY KEY (invocation_id, seq)
) STRICT;
