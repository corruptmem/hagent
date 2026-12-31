-- TASK-300: harness requests for the config files of HA (design-machine
-- section 5.20).
--
-- The new kinds:
--   config_files  the right to read the config files and to propose changes.
--   file_change   one change of config files. Its old and its new contents are
--                 in machine_request_files. They can hold private data of HA.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with
-- the same columns, rows and rowids, and the same indexes. A release before
-- this one can read the table, but not a row of a new kind.
--
-- A later migration that builds machine_requests again must also make the
-- trigger machine_requests_files again.

CREATE TABLE machine_requests_new (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN (
        'ha_scope', 'egress', 'radio', 'notes', 'automations',
        'automation_change', 'config_files', 'file_change'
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
CREATE UNIQUE INDEX machine_requests_operation
    ON machine_requests (json_extract(access, '$.automation_id'))
    WHERE kind = 'automation_change'
    AND json_extract(access, '$.started') IS NOT NULL;
-- One pending operation on the config files for the whole app, for all agents
-- and also after a restart.
CREATE UNIQUE INDEX machine_requests_file_operation
    ON machine_requests (kind)
    WHERE kind = 'file_change'
    AND json_extract(access, '$.started') IS NOT NULL;

CREATE TABLE machine_request_files (
    request_id TEXT NOT NULL,
    path TEXT NOT NULL,
    -- No content is no file: a new or a deleted one.
    old TEXT,
    new TEXT,
    PRIMARY KEY (request_id, path)
) STRICT;

CREATE TRIGGER machine_requests_files AFTER DELETE ON machine_requests
WHEN OLD.kind = 'file_change' BEGIN
    DELETE FROM machine_request_files WHERE request_id = OLD.id;
END;
