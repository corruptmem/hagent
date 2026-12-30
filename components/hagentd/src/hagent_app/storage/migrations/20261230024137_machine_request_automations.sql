-- TASK-290: harness requests for automations (design-machine section 5.10).
--
-- The new kinds:
--   automations        rights on the automations, a list of parts.
--   automation_change  one new or changed automation, with its content before
--                      and after. It can hold private data of HA.
--   notes              the kind of TASK-291. Both migrations have the same
--                      list, so their order does not matter.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with
-- the same columns, rows and rowids, and the same indexes. No trigger and no
-- other table refers to machine_requests. A release before this one can read
-- the table, but not a row of a new kind.

CREATE TABLE machine_requests_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN (
        'ha_scope', 'egress', 'radio', 'notes', 'automations',
        'automation_change'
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
