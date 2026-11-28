-- Task-66.7: the would-be writes of code agents in shadow mode
-- (design-code-first 16).
--
-- A code agent with the mode 'shadow' runs on real invocations. The app
-- carries out none of its writes. It stores each write here instead, one
-- row for each target, so that a later comparison can set the writes of
-- the shadow agent beside the writes of an old agent at the same time.
--
-- kind is 'ha_write' (ha.call_service or ha.admin_change), 'output' (a
-- value of a managed output, from output.set or from the outputs of the
-- result), 'peer_message' (peer.send) or 'write' (another write tool).
-- tool is the tool name, or 'result' for the outputs of the result.
-- target names what the write acts on: the service, the admin command, the
-- output key or the peer agent ID. entities lists the HA entities that the
-- call names (JSON). arguments holds the call in the form of the audit
-- request (JSON); a peer message keeps its text. value holds the value of an
-- output (JSON). audit_id is the row of tool_audit with the status
-- 'dry_run', or NULL for the outputs of the result.

CREATE TABLE code_shadow_writes (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('ha_write', 'output', 'peer_message', 'write')),
    tool TEXT NOT NULL,
    target TEXT,
    entities TEXT NOT NULL DEFAULT '[]',
    arguments TEXT NOT NULL,
    value TEXT,
    audit_id INTEGER
) STRICT;

CREATE INDEX code_shadow_writes_agent
    ON code_shadow_writes (agent_id, created_at);
CREATE INDEX code_shadow_writes_invocation
    ON code_shadow_writes (invocation_id);
