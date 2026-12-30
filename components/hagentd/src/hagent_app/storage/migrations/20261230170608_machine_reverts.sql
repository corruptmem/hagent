-- TASK-292.34: the revert that runs (design-machine section 14).
--
-- A row is there from the save of the broken version to the last step before the
-- start of the machine. A row at the start of the app means that the app stopped in
-- the middle: it does the revert again from the restore.
--   version       the version that the machine goes back to.
--   broken        the version with the state before the revert.
--   mount_broken  1: the operator asked for /mnt/broken.
--   installation_id  the install that began the revert. Only it goes on.
CREATE TABLE machine_reverts (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    version TEXT NOT NULL,
    broken TEXT NOT NULL,
    mount_broken INTEGER NOT NULL,
    installation_id TEXT NOT NULL,
    started_at TEXT NOT NULL
) STRICT;
