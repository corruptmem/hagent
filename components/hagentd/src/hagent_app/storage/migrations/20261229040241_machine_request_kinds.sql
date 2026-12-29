-- TASK-260: requests for the radio permission and for egress hosts
-- (design-machine section 5.10).
--
-- The new kinds are 'radio' and 'egress'. The column ha gets the name access:
-- it holds the JSON of the field of the kind.
--   ha_scope  the object of the field ha, as before.
--   egress    a list of entries, for example ["api.example.com:443"].
--   radio     true.
--
-- The new column seen_version holds the definition version that an approval
-- saw. It orders an approval that saved no version of its own. An old row has
-- NULL: nobody knows which version it saw.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with
-- the same rows and rowids, and the same indexes. No trigger and no other
-- table refers to machine_requests. A release before this one cannot read the
-- table.

CREATE TABLE machine_requests_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('ha_scope', 'egress', 'radio')),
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
    inbox)
SELECT rowid, id, agent_id, kind, state, reason, ha, message_id, decision,
    created_at, expires_at, updated_at, undos, inbox
FROM machine_requests;

DROP TABLE machine_requests;

ALTER TABLE machine_requests_new RENAME TO machine_requests;

CREATE INDEX machine_requests_agent ON machine_requests (agent_id, created_at);
CREATE INDEX machine_requests_open ON machine_requests (expires_at)
    WHERE state = 'open';
