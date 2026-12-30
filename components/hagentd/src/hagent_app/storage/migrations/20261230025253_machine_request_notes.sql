-- TASK-291: requests for the right to change notes (design-machine section 5.10).
--
-- The new kind is 'notes'. Its access is true. The kinds 'automations' and
-- 'automation_change' are for TASK-290: that branch builds the table again with the
-- same list, so the two migrations can run in each order.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with the same
-- columns, rows and rowids, and the same indexes. No trigger and no other table
-- refers to machine_requests.

CREATE TABLE machine_requests_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN (
        'ha_scope', 'egress', 'radio', 'notes', 'automations', 'automation_change'
    )),
    state TEXT NOT NULL CHECK (state IN (
        'open', 'approved', 'partially_approved', 'denied', 'expired',
        'withdrawn', 'revoked'
    )),
    reason TEXT NOT NULL,
    access TEXT NOT NULL,
    message_id TEXT NOT NULL,
    decision TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    undos TEXT NOT NULL DEFAULT '[]',
    inbox TEXT NOT NULL DEFAULT 'default',
    seen_version INTEGER
) STRICT;

INSERT INTO machine_requests_new (rowid, id, agent_id, kind, state, reason,
    access, message_id, decision, created_at, expires_at, updated_at, undos,
    inbox, seen_version)
SELECT rowid, id, agent_id, kind, state, reason, access, message_id, decision,
    created_at, expires_at, updated_at, undos, inbox, seen_version
FROM machine_requests;

DROP TABLE machine_requests;

ALTER TABLE machine_requests_new RENAME TO machine_requests;

CREATE INDEX machine_requests_agent ON machine_requests (agent_id, created_at);
CREATE INDEX machine_requests_open ON machine_requests (expires_at)
    WHERE state = 'open';

-- The list of the changes of notes (machine/note_api.py) reads few rows of a large
-- table. A query must name the tools literally so that SQLite can use the index.
CREATE INDEX tool_audit_notes ON tool_audit (agent_id, id)
    WHERE tool IN ('notes.set', 'notes.restore');
