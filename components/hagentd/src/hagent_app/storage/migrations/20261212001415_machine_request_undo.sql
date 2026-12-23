-- TASK-210.42: the undo of a decision on a harness request (design-machine
-- section 5.10).
--
-- The operator can undo an approval or a denial. An undo of a grant takes
-- back the scope that the grant added. Before expires_at, the request is
-- open again. After it, an undo of a grant gives the new state 'revoked'.
--   undos  JSON list of the undos of the request, oldest first. Each entry
--          holds the undone decision, the new definition version (or
--          null), what the undo took back and what it kept.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with
-- the same columns in the same order, the same rows and rowids, and the same
-- indexes, plus the column undos at the end. No trigger and no other table
-- refers to machine_requests. A release before this one cannot read the
-- state 'revoked'. Only an undo of the operator writes it.

CREATE TABLE machine_requests_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('ha_scope')),
    state TEXT NOT NULL CHECK (state IN (
        'open', 'approved', 'partially_approved', 'denied', 'expired',
        'withdrawn', 'revoked'
    )),
    reason TEXT NOT NULL,
    ha TEXT NOT NULL,
    message_id TEXT NOT NULL,
    decision TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    undos TEXT NOT NULL DEFAULT '[]'
) STRICT;

INSERT INTO machine_requests_new (rowid, id, agent_id, kind, state, reason,
    ha, message_id, decision, created_at, expires_at, updated_at)
SELECT rowid, id, agent_id, kind, state, reason, ha, message_id, decision,
    created_at, expires_at, updated_at
FROM machine_requests;

DROP TABLE machine_requests;

ALTER TABLE machine_requests_new RENAME TO machine_requests;

CREATE INDEX machine_requests_agent ON machine_requests (agent_id, created_at);
CREATE INDEX machine_requests_open ON machine_requests (expires_at)
    WHERE state = 'open';
