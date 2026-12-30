-- TASK-293.9: the versions that the operator saves (design-machine section
-- 11). The new reason is 'operator'.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with
-- the same columns, rows and rowids, and the same index. No trigger and no
-- other table refers to machine_versions. A release before this one can read
-- the table. It does not know the name of an operator snapshot, so it neither
-- shows nor removes that version.

CREATE TABLE machine_versions_new (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    snapshot TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN (
        'agent', 'schedule', 'definition_change', 'before_revert', 'operator'
    )),
    label TEXT NOT NULL DEFAULT '',
    definition_version INTEGER,
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    PRIMARY KEY (agent_id, snapshot)
) STRICT;

INSERT INTO machine_versions_new (rowid, agent_id, snapshot, reason, label,
    definition_version, created_at, deleted_at)
SELECT rowid, agent_id, snapshot, reason, label, definition_version,
    created_at, deleted_at
FROM machine_versions;

DROP TABLE machine_versions;

ALTER TABLE machine_versions_new RENAME TO machine_versions;

CREATE INDEX machine_versions_saves
    ON machine_versions (agent_id, reason, created_at);
