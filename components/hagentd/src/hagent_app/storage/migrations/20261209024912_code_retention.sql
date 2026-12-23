-- TASK-66.16: the retention of the audit and trace rows of code agents
-- (design-code-first 10.2 and 11.3, code/retention.py).
--
-- 1. tool_audit.code_read is 1 for a permitted read from code: a call of
--    origin 'code' that changes no HA state, writes nothing and is not of
--    an audited tool. The executor sets it when it writes the row. Only
--    these rows go by the retention rule. Rows of HA changes, of audited
--    tools and of denied calls keep 0 and stay. tool_audit is STRICT:
--    SQLite runs a quick check of a STRICT table after each ADD COLUMN,
--    so the statement reads each row once. It writes no row.
--    This migration does not set the flag on earlier rows: an UPDATE of a
--    large table would hold the start of the app. The background prune
--    deletes the earlier read rows by tool name instead (code_retention_
--    legacy).
-- 2. tool_audit_code_read serves the age rule and the cap of each agent.
--    It is partial, so the other rows add no index entries.
--    code_turns_agent_id serves the turn batches of one agent in ID order.
-- 3. code_retention holds the prune marks of each agent. Each turn of the
--    agent with an ID up to turns_through is deleted, or is kept by an
--    exception (a pinned turn). Each turn up to calls_through has no tool
--    call index any more. The inspect API reads the marks to tell a pruned
--    turn from an unknown ID.
-- 4. code_retention_legacy holds the position of the background prune in
--    the audit rows of origin 'code' that were written before this
--    migration: through is the last such row, next_id the next row to look
--    at. The prune deletes the read rows among them by tool name.
-- 5. The rows of code_wakes and code_fingerprints of a deleted agent go.
--    The app now deletes them with the agent (agents/store.py).

ALTER TABLE tool_audit ADD COLUMN code_read INTEGER NOT NULL DEFAULT 0;

CREATE INDEX tool_audit_code_read
    ON tool_audit (agent_id, created_at) WHERE code_read = 1;

CREATE INDEX code_turns_agent_id ON code_turns (agent_id, id);

CREATE TABLE code_retention (
    agent_id TEXT PRIMARY KEY,
    turns_through INTEGER NOT NULL DEFAULT 0,
    calls_through INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE code_retention_legacy (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    through INTEGER NOT NULL,
    next_id INTEGER NOT NULL
) STRICT;

INSERT INTO code_retention_legacy (id, through, next_id)
SELECT 1, COALESCE(MAX(id), 0), 0 FROM tool_audit;

DELETE FROM code_wakes
WHERE agent_id NOT IN (SELECT id FROM agents WHERE deleted_at IS NULL);

DELETE FROM code_fingerprints
WHERE agent_id NOT IN (SELECT id FROM agents WHERE deleted_at IS NULL);
