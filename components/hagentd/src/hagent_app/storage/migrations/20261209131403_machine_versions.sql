-- TASK-210.7: the versions of a machine and its backup exclusions.
--
-- A version is an Incus snapshot of the root file system of a machine.
-- Incus holds the snapshot and its exclusive size. machine_versions holds
-- what Incus does not: the label, the reason, the definition version of
-- a definition-change version, and the time of each agent save. A row
-- stays with deleted_at when the outer shell removes its snapshot, so the
-- runaway limit of 60 agent saves a day still counts it. The outer shell
-- deletes such rows after 2 days.
--
-- machine_backup holds the exclusions of the export (PUT /backup).
--
-- Cost: two new tables. No row of another table changes.

CREATE TABLE machine_versions (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    snapshot TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN (
        'agent', 'schedule', 'definition_change', 'before_revert'
    )),
    label TEXT NOT NULL DEFAULT '',
    definition_version INTEGER,
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    PRIMARY KEY (agent_id, snapshot)
) STRICT;

CREATE INDEX machine_versions_saves
    ON machine_versions (agent_id, reason, created_at);

CREATE TABLE machine_backup (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    exclude TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;
